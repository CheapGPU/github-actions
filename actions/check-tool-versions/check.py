"""Validate a consumer against the current main commits of its action sources."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

SOURCE = Path(__file__).resolve().parents[2]
REPOSITORY = "CheapGPU/github-actions"
SHA = re.compile(r"[0-9a-f]{40}")
VM_TOOLS = (
    "vm-cpu-profiles/vm_test.py",
    "vm-cpu-profiles/vm_cpu_profiles.py",
    "capture-vm-console/qemu_shutdown.py",
    "capture-vm-console/systemd_boot_failure.py",
)
# GitHub requires literal uses targets. Include quoted scalars and YAML anchors.
USES = re.compile(
    r"""(?m)(?:^|[\s{,])['"]?uses['"]?\s*:\s*(?:&[\w-]+\s+)?['"]?([\w.-]+/[\w./-]+)@([^'"\s,}]+)"""
)


def vm_lock(revision):
    return {
        "revision": revision,
        "sha256": {
            name: hashlib.sha256((SOURCE / "actions" / name).read_bytes()).hexdigest()
            for name in VM_TOOLS
        },
    }


def public_main():
    # Only query this fixed public source. Other repositories resolve their own
    # main inside their workflow, without passing us any cross-repository token.
    request = Request(f"https://api.github.com/repos/{REPOSITORY}/git/ref/heads/main")
    if token := os.environ.get("GITHUB_TOKEN"):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request) as response:
            ref = json.load(response)
        commit = ref["object"]
        if (
            ref["ref"] == "refs/heads/main"
            and commit["type"] == "commit"
            and SHA.fullmatch(commit["sha"])
        ):
            return commit["sha"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Cannot resolve {REPOSITORY} main ({error})") from error
    raise SystemExit(f"Invalid main reference for {REPOSITORY}")


def check(root, revision, additional):
    """Read data only. Never import or run anything in the candidate."""
    if not SHA.fullmatch(revision):
        raise ValueError("Pin the checker to a full commit SHA")
    upstream = public_main()
    # An indirect caller may have no reference to the checker in its checkout.
    # Its stale tool files cannot establish the hashes of the current release.
    if revision != upstream:
        return [
            f"Update {REPOSITORY}/actions/check-tool-versions from {revision} to {upstream} (main)"
        ]
    sources = {REPOSITORY.lower(): upstream}
    if additional:
        repo, _, sha = additional.lower().partition("@")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or repo in sources or not SHA.fullmatch(sha):
            raise ValueError("Expected an additional main as owner/repository@full-commit-SHA")
        sources[repo] = sha
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    tracked = set(paths.decode().split("\0")) - {""}
    errors = []
    for name in sorted(tracked):
        path = Path(name)
        workflow = name.startswith(".github/workflows/") and path.suffix in (".yml", ".yaml")
        if not (workflow or path.name in ("action.yml", "action.yaml", "vm-tools.json")):
            continue
        target = root / name
        if target.is_symlink():
            errors.append(f"{name}: expected a regular file")
            continue
        if path.name == "vm-tools.json":
            if json.loads(target.read_text()) != vm_lock(revision):
                errors.append(f"{name}: regenerate with check.py --print-vm-lock at {revision}")
            continue
        text = "\n".join(
            line for line in target.read_text().splitlines() if not line.lstrip().startswith("#")
        )
        for match in USES.finditer(text):
            action, actual = match.groups()
            repository = "/".join(action.lower().split("/", 2)[:2])
            expected = sources.get(repository)
            if expected and actual != expected:
                errors.append(f"{name}: pin {action} to {expected}")

    manifest = ".github/ci-tool-copies.json"
    if manifest in tracked:
        if (root / manifest).is_symlink():
            raise ValueError("Expected a regular copy manifest")
        copies = json.loads((root / manifest).read_text())
        if not isinstance(copies, dict) or not copies:
            raise ValueError("Expected a nonempty mapping of vendored files")
        for local, original in copies.items():
            source = SOURCE / "actions" / original
            if (
                local not in tracked
                or (root / local).is_symlink()
                or not source.resolve().is_relative_to(SOURCE / "actions")
                or not source.is_file()
                or (root / local).read_bytes() != source.read_bytes()
            ):
                errors.append(f"{local}: expected a copy of actions/{original} at {revision}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--additional-main", default="")
    parser.add_argument("--print-vm-lock", action="store_true")
    args = parser.parse_args()
    if not SHA.fullmatch(args.revision):
        parser.error("A full commit SHA is required")
    if args.print_vm_lock:
        print(json.dumps(vm_lock(args.revision), indent=2))
        return
    errors = check(Path.cwd(), args.revision, args.additional_main)
    if errors:
        raise SystemExit("\n".join(errors))
    print("Checked shared CI tools at", args.revision)


if __name__ == "__main__":
    main()
