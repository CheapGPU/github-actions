import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


spec = importlib.util.spec_from_file_location(
    'tools', Path(__file__).parents[1] / 'actions/check-tool-versions/check.py')
tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tools)
REV = 'a' * 40


class ToolVersions(unittest.TestCase):
    def test_workflow_local_action_vm_download_and_offline_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            files = {
                '.github/workflows/main.yml': (
                    f"uses: CheapGPU/github-actions/.github/workflows/nested-vm.yml@{REV}\n"
                    "# uses: CheapGPU/github-actions/actions/demo@main\n"),
                '.github/actions/test/action.yml': (
                    f"- uses: &setup 'CheapGPU/github-actions/actions/setup-libvirt@{REV}'\n"
                    f"- uses: example/tools/actions/run@{REV}\n"
                    "- uses: actions/checkout@v4\n"),
                'scripts/vm-tools.json': json.dumps(tools.vm_lock(REV)),
                '.github/ci-tool-copies.json': json.dumps({'scope.py': 'ci-scope/scope.py'}),
                'scope.py': (tools.SOURCE / 'actions/ci-scope/scope.py').read_text(),
            }
            for name, data in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(data)
            subprocess.run(['git', 'add', '.'], cwd=root, check=True)
            pins = 'example/tools/actions/run@' + REV
            self.assertEqual(tools.check(root, REV, pins), [])
            for name in list(files)[:2]:
                (root / name).write_text(files[name].replace(REV, 'main'))
            lock = tools.vm_lock(REV)
            lock['sha256']['capture-vm-console/systemd_boot_failure.py'] = 'b' * 64
            (root / 'scripts/vm-tools.json').write_text(json.dumps(lock))
            (root / 'scope.py').write_text('modified')
            errors = tools.check(root, REV, pins)
            self.assertEqual(len(errors), 5)
            for name in set(files) - {'.github/ci-tool-copies.json'}:
                self.assertTrue(any(name in error for error in errors))

    def test_rejects_floating_versions(self):
        with self.assertRaises(ValueError):
            tools.pins_from('example/tools@main')
        with self.assertRaises(ValueError):
            tools.check(Path.cwd(), 'main', '')
