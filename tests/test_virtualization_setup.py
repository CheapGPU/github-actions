import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class VirtualizationSetupTests(unittest.TestCase):
    def run_setup(self, mode="libvirt", fail_command="", ipv4="true", extra="", budget="", block=""):
        script = Path(__file__).parents[1] / "actions/setup-libvirt/install.sh"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls = root / 'calls.jsonl'
            sudo = root / 'sudo'
            output = root / 'output'
            # Exercise the real timeout and shell with a controlled APT process.
            sudo.write_text('#!/usr/bin/env python3\nimport json,os,sys\n'
                'args = sys.argv[1:]\n'
                'if args[0] == "timeout": os.execvp("timeout", args)\n'
                'if sys.argv[0].endswith("/apt-get"): args.insert(0, "apt-get")\n'
                'with open(os.environ["SETUP_CALLS"], "a") as out:\n'
                ' out.write(json.dumps(args)+"\\n")\n'
                'if os.environ["BLOCK"] in args:\n'
                ' import signal\n'
                ' signal.pause()\n'
                'raise SystemExit(19 if os.environ["FAIL_COMMAND"] in sys.argv else 0)\n')
            sudo.chmod(0o755)
            (root / 'apt-get').symlink_to(sudo)
            result = subprocess.run(['bash', str(script), mode, ipv4, extra],
                env={**os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH'],
                     'APT_DOWNLOAD_SECONDS': budget, 'BLOCK': block, 'GITHUB_OUTPUT': str(output),
                     'SETUP_CALLS': str(calls), 'FAIL_COMMAND': fail_command},
                capture_output=True, text=True, timeout=10)
            commands = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
            if commands:
                self.assertEqual(commands.pop(0), ["/usr/bin/python3", str(script.parent / "../setup-ubuntu-mirror/configure.py")])
            result.outputs = output.read_text().splitlines() if output.exists() else []
            return result, commands

    def test_default_libvirt_mode_installs_and_verifies_system_stack(self):
        result, calls = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], ['apt-get', '-o', 'Acquire::ForceIPv4=true', 'update', '--error-on=any'])
        self.assertIn('libvirt-daemon-system', calls[1])
        self.assertIn('libvirt-clients', calls[1])
        self.assertEqual(calls[2:], [['systemctl', 'start', 'libvirtd.socket'],
                                    ['virsh', '--connect', 'qemu:///system', 'version']])

    def test_direct_qemu_mode_prepares_tools_without_system_libvirt(self):
        result, calls = self.run_setup('qemu')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [['apt-get', '-o', 'Acquire::ForceIPv4=true', 'update', '--error-on=any'],
            ['env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', '-o', 'Acquire::ForceIPv4=true', 'install', '--yes',
             '--no-install-recommends', 'qemu-system-x86', 'qemu-utils', 'xorriso']])

    def test_extra_packages_keep_default_apt_transport(self):
        result, calls = self.run_setup('qemu', ipv4='false', extra='build-essential curl python3')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], ['apt-get', 'update', '--error-on=any'])
        self.assertEqual(calls[1][-3:], ['build-essential', 'curl', 'python3'])

    def test_download_budget_leaves_installation_offline(self):
        result, calls = self.run_setup('qemu', extra='curl python3', budget='120')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.outputs, ['result=ready'])
        refresh, fetch, install = calls
        self.assertIn('--error-on=any', refresh)
        for command in (refresh, fetch, install):
            self.assertIn('Acquire::ForceIPv4=true', command)
        self.assertIn('--download-only', fetch)
        self.assertIn('--no-download', install)
        self.assertEqual(fetch[fetch.index('install'):], install[install.index('install'):])
        self.assertEqual(install[-2:], ['curl', 'python3'])

    def test_only_download_expiry_requests_another_runner(self):
        for phase in ('update', '--download-only'):
            with self.subTest(phase=phase):
                result, calls = self.run_setup(budget='1', block=phase)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.outputs, ['result=runner-apt-timeout'])
                self.assertIn(phase, calls[-1])
        for phase in ('update', '--download-only', '--no-download'):
            with self.subTest(error=phase):
                result, calls = self.run_setup(budget='120', fail_command=phase)
                self.assertEqual(result.returncode, 19, result.stderr)
                self.assertEqual(result.outputs, [])
                self.assertIn(phase, calls[-1])

    def test_invalid_package_cannot_change_apt_options(self):
        result, calls = self.run_setup('qemu', extra='--allow-unauthenticated')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_unknown_mode_and_failed_install_cannot_start_daemons(self):
        for mode in ('unknown', '', 'QEMU'):
            with self.subTest(mode=mode):
                result, calls = self.run_setup(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])
        for mode in ('qemu', 'libvirt'):
            with self.subTest(mode=mode):
                result, calls = self.run_setup(mode, fail_command='install')
                self.assertEqual(result.returncode, 19)
                self.assertEqual(len(calls), 2)

    def test_failed_index_refresh_preserves_exit_and_stops_before_install(self):
        result, calls = self.run_setup(fail_command='update')
        self.assertEqual(result.returncode, 19)
        self.assertEqual(calls, [['apt-get', '-o', 'Acquire::ForceIPv4=true', 'update', '--error-on=any']])
        line, = [line for line in result.stdout.splitlines() if line.startswith('VM_RUNNER ')]
        observation = json.loads(line.removeprefix('VM_RUNNER '))
        self.assertIn('model_name', observation)
        self.assertGreater(observation['affinity_cpus'], 0)
        self.assertIsInstance(observation['kvm_device'], bool)
