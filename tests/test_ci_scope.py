import json
import subprocess
import tempfile
import unittest
from pathlib import Path

SCOPE = Path(__file__).resolve().parents[1] / "actions/ci-scope/scope.py"


class CandidateScopeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-q")
        self.git("config", "user.email", "ci@example.test")
        self.git("config", "user.name", "CI Scope Test")
        self.base = self.commit("source.rs", "code")
        (self.root / "policy.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "main_branch": "main",
                    "jobs": ["acceptance"],
                    "rules": [
                        {"patterns": ["README.md", "docs/*"], "jobs": [], "reason": "docs only"}
                    ],
                    "always_run_on_main_push": [],
                    "gated_jobs": [],
                }
            )
        )

    def git(self, *arguments):
        return subprocess.check_output(["git", *arguments], cwd=self.root, text=True).strip()

    def commit(self, name, content):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
        self.git("add", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def select(self, event_name, payload, *, revision=None):
        event = self.root / "event.json"
        output = self.root / "output"
        event.write_text(json.dumps(payload))
        output.write_text("")
        result = subprocess.run(
            ["python3", str(SCOPE), "policy.json"],
            cwd=self.root,
            env={
                "GITHUB_EVENT_NAME": event_name,
                "GITHUB_EVENT_PATH": str(event),
                "GITHUB_OUTPUT": str(output),
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_SHA": revision or self.git("rev-parse", "HEAD"),
            },
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(output.read_text().removeprefix("selection="))["acceptance"]

    def test_pr_skips_docs_only_when_event_base_matches_test_merge(self):
        self.commit("docs/asset.png", "docs")
        self.assertFalse(
            self.select("pull_request", {"pull_request": {"base": {"sha": self.base}}})
        )
        self.commit("README.md", "docs")
        self.assertTrue(self.select("pull_request", {"pull_request": {"base": {"sha": self.base}}}))

    def test_merge_queue_includes_changes_from_each_commit(self):
        head = self.commit("README.md", "docs")
        self.assertFalse(
            self.select("merge_group", {"merge_group": {"head_sha": head, "base_sha": self.base}})
        )
        (self.root / "docs").mkdir()
        self.git("mv", "source.rs", "docs/source.rs")
        self.git("commit", "-qm", "Move a build input into documentation")
        head = self.git("rev-parse", "HEAD")
        self.assertTrue(
            self.select("merge_group", {"merge_group": {"head_sha": head, "base_sha": self.base}})
        )

    def test_empty_unknown_or_manual_selects_work(self):
        self.assertTrue(
            self.select(
                "merge_group", {"merge_group": {"head_sha": self.base, "base_sha": self.base}}
            )
        )
        self.assertTrue(self.select("merge_group", {}))
        self.assertTrue(self.select("workflow_dispatch", {}))
