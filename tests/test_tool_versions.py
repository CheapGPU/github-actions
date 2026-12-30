import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "tools", Path(__file__).parents[1] / "actions/check-tool-versions/check.py"
)
tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tools)
REV = "a" * 40
OTHER = "b" * 40


class ToolVersions(unittest.TestCase):
    def setUp(self):
        self.request = self.enterContext(patch.object(tools, "urlopen"))
        self.request.side_effect = lambda request: io.BytesIO(
            json.dumps(
                {"ref": "refs/heads/main", "object": {"type": "commit", "sha": REV}}
            ).encode()
        )

    def test_rejects_a_consistently_old_release_even_for_indirect_callers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            lock = root / "vm-tools.json"
            lock.write_text(json.dumps(tools.vm_lock(OTHER)))
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            errors = tools.check(root, OTHER, "")
            self.assertIn(REV, errors[0])
            self.request.assert_called_once()
            request = self.request.call_args.args[0]
            self.assertEqual(
                request.full_url,
                "https://api.github.com/repos/CheapGPU/github-actions/git/ref/heads/main",
            )

    def test_cannot_verify_main(self):
        for reply in [
            OSError("unavailable"),
            b"{}",
            b"not json",
            b'{"ref":"refs/heads/main","object":{"type":"commit","sha":"bad"}}',
            json.dumps(
                {"ref": "refs/tags/main", "object": {"type": "commit", "sha": REV}}
            ).encode(),
        ]:
            with self.subTest(reply=reply), self.assertRaises(SystemExit):
                self.request.side_effect = [
                    reply if isinstance(reply, OSError) else io.BytesIO(reply)
                ]
                tools.check(Path.cwd(), REV, "")

    def test_workflow_local_action_vm_download_and_offline_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            files = {
                ".github/workflows/main.yml": (
                    f"uses: CheapGPU/github-actions/.github/workflows/nested-vm.yml@{REV}\n"
                    "# uses: CheapGPU/github-actions/actions/demo@main\n"
                ),
                ".github/actions/test/action.yml": (
                    f"- uses: &setup 'CheapGPU/github-actions/actions/setup-libvirt@{REV}'\n"
                    f"- uses: example/tools/actions/run@{OTHER}\n"
                    f"- uses: example/tools/.github/workflows/a.yml@{OTHER}\n"
                    "- uses: example/tools-other/actions/demo@v1\n"
                    "- uses: actions/checkout@v4\n"
                ),
                "scripts/vm-tools.json": json.dumps(tools.vm_lock(REV)),
                ".github/ci-tool-copies.json": json.dumps({"scope.py": "ci-scope/scope.py"}),
                "scope.py": (tools.SOURCE / "actions/ci-scope/scope.py").read_text(),
            }
            for name, data in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(data)
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            pins = "example/tools@" + OTHER
            self.assertEqual(tools.check(root, REV, pins), [])
            self.request.assert_called_once()
            self.assertEqual(len(tools.check(root, REV, "example/tools@" + REV)), 2)
            for name in list(files)[:2]:
                (root / name).write_text(files[name].replace(REV, "main").replace(OTHER, "main"))
            lock = tools.vm_lock(REV)
            lock["sha256"]["capture-vm-console/systemd_boot_failure.py"] = "b" * 64
            (root / "scripts/vm-tools.json").write_text(json.dumps(lock))
            (root / "scope.py").write_text("modified")
            errors = tools.check(root, REV, pins)
            self.assertEqual(len(errors), 6)
            for name in set(files) - {".github/ci-tool-copies.json"}:
                self.assertTrue(any(name in error for error in errors))

    def test_rejects_floating_versions(self):
        for invalid in (
            "example/tools@main",
            "example/tools@",
            "example/tools/path@" + REV,
            "CheapGPU/github-actions@" + OTHER,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                tools.check(Path.cwd(), REV, invalid)
        with self.assertRaises(ValueError):
            tools.check(Path.cwd(), "main", "")
