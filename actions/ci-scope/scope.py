"""Classify the changed paths in a GitHub Actions candidate."""

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

SHA = re.compile(r"[a-f0-9]{40}")
JOB = re.compile(r"[a-z][a-z0-9-]*")


def load_policy(path):
    raw = Path(path).read_bytes()
    policy = json.loads(raw)
    keys = {"version", "main_branch", "jobs", "rules", "always_run_on_main_push", "gated_jobs"}
    if (
        not isinstance(policy, dict)
        or set(policy) != keys
        or type(policy["version"]) is not int
        or policy["version"] != 1
    ):
        raise ValueError("unsupported CI scope policy")
    jobs = policy["jobs"]
    if (
        not isinstance(jobs, list)
        or not jobs
        or len(set(jobs)) != len(jobs)
        or any(not isinstance(job, str) or not JOB.fullmatch(job) for job in jobs)
    ):
        raise ValueError("scope jobs must be unique job identifiers")
    if not isinstance(policy["main_branch"], str) or not policy["main_branch"]:
        raise ValueError("main_branch is required")
    for field in ("always_run_on_main_push", "gated_jobs"):
        values = policy[field]
        if (
            not isinstance(values, list)
            or len(set(values)) != len(values)
            or not set(values) <= set(jobs)
        ):
            raise ValueError(f"{field} must name unique scope jobs")
    if not isinstance(policy["rules"], list):
        raise ValueError("scope rules must be a list")
    for rule in policy["rules"]:
        if not isinstance(rule, dict) or set(rule) != {"patterns", "jobs", "reason"}:
            raise ValueError("each scope rule needs patterns, jobs and a reason")
        if (
            not isinstance(rule["patterns"], list)
            or not rule["patterns"]
            or any(
                not isinstance(pattern, str)
                or not pattern
                or pattern.startswith("/")
                or ".." in PurePosixPath(pattern).parts
                for pattern in rule["patterns"]
            )
        ):
            raise ValueError("scope patterns must be relative paths")
        if (
            not isinstance(rule["jobs"], list)
            or len(set(rule["jobs"])) != len(rule["jobs"])
            or not set(rule["jobs"]) <= set(jobs)
        ):
            raise ValueError("scope rule names unknown jobs")
        if not isinstance(rule["reason"], str) or not rule["reason"].strip():
            raise ValueError("each scope rule needs a review reason")
    return policy, hashlib.sha256(raw).hexdigest()


def validate_files(files):
    if not isinstance(files, list) or len(files) != len(set(files)):
        raise ValueError("changed files must be a unique list")
    for name in files:
        if (
            not isinstance(name, str)
            or not name
            or name.startswith("/")
            or ".." in PurePosixPath(name).parts
            or "\x00" in name
        ):
            raise ValueError("changed file is not a repository-relative path")


def classify(policy, files, event_name, ref, full=False, *, scoped_merge_group=False):
    validate_files(files)
    if event_name == "merge_group" and not scoped_merge_group:
        return {job: True for job in policy["jobs"]}, "merge-group-validation"
    selected = set()
    reason = "scoped-diff"
    supported = (
        ("pull_request", "push", "merge_group") if scoped_merge_group else ("pull_request", "push")
    )
    if full or not files or event_name not in supported:
        selected.update(policy["jobs"])
        reason = "full-validation" if full or event_name not in supported else "empty-diff"
    else:
        for name in files:
            for rule in policy["rules"]:
                if any(fnmatch.fnmatchcase(name, pattern) for pattern in rule["patterns"]):
                    selected.update(rule["jobs"])
                    break
            else:
                selected.update(policy["jobs"])
                reason = "unclassified-path"
    if event_name == "push" and ref == "refs/heads/" + policy["main_branch"]:
        selected.update(policy["always_run_on_main_push"])
    return {job: job in selected for job in policy["jobs"]}, reason


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE).decode("utf-8").strip()


def changed_files(base, revision):
    # A rename can cross a scope boundary. Classify both paths.
    raw = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", base, revision, "--"],
        stderr=subprocess.PIPE,
    )
    files = sorted(set(raw.decode("utf-8").split("\x00")) - {""})
    validate_files(files)
    return files


def candidate_changes(event_name, event, revision):
    if event_name == "pull_request":
        base = event["pull_request"]["base"]["sha"]
    elif event_name == "merge_group":
        group = event["merge_group"]
        if group["head_sha"] != revision:
            raise ValueError("merge group does not identify the candidate")
        base = group["base_sha"]
    else:
        return None
    if not isinstance(base, str) or not SHA.fullmatch(base):
        raise ValueError("event does not identify a base SHA")
    if event_name == "pull_request" and git("rev-parse", "--verify", f"{revision}^1") != base:
        raise ValueError("pull request base does not match the test merge parent")
    git("merge-base", "--is-ancestor", base, revision)
    return changed_files(base, revision)


def select(policy, event_name, ref, revision, event_path):
    if not SHA.fullmatch(revision) or git("rev-parse", "HEAD") != revision:
        raise ValueError("scope evaluation requires the exact candidate checkout")
    try:
        event = json.loads(Path(event_path).read_text())
        files = candidate_changes(event_name, event, revision)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        # Missing evidence cannot justify skipping any work.
        files = None
    return classify(
        policy, files or [], event_name, ref, full=files is None, scoped_merge_group=True
    )


if __name__ == "__main__":
    path = Path(sys.argv[1])
    if path.is_absolute() or not path.resolve().is_relative_to(Path.cwd()):
        raise ValueError("scope policy must be inside the candidate checkout")
    policy, _ = load_policy(path)
    jobs, reason = select(
        policy,
        os.environ["GITHUB_EVENT_NAME"],
        os.environ["GITHUB_REF"],
        os.environ["GITHUB_SHA"],
        os.environ["GITHUB_EVENT_PATH"],
    )
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("selection=" + json.dumps(jobs, separators=(",", ":")), file=output)
    print(f"CI scope {reason}: {json.dumps(jobs)}")
