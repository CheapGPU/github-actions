import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class VirtualizationSetupTests(unittest.TestCase):
    def run_setup(
        self, mode="libvirt", fail_command="", ipv4="true", extra="", budget="", block="", cli=None
    ):
        script = Path(__file__).parents[1] / "actions/setup-ubuntu-mirror/install.py"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls = root / "calls.jsonl"
            sudo = root / "sudo"
            output = root / "output"
            # Exercise the real timeout and shell with a controlled APT process.
            sudo.write_text(
                "#!/usr/bin/env python3\nimport json,os,sys\n"
                "args = sys.argv[1:]\n"
                'if args[0] == "timeout": os.execvp("timeout", args)\n'
                'if sys.argv[0].endswith("/apt-get"): args.insert(0, "apt-get")\n'
                'with open(os.environ["SETUP_CALLS"], "a") as out:\n'
                ' out.write(json.dumps(args)+"\\n")\n'
                'if os.environ["BLOCK"] in args:\n'
                " import signal\n"
                " signal.pause()\n"
                'raise SystemExit(19 if os.environ["FAIL_COMMAND"] in sys.argv else 0)\n'
            )
            sudo.chmod(0o755)
            (root / "apt-get").symlink_to(sudo)
            command = ["/usr/bin/python3", "-I", str(script), mode, ipv4, extra, budget]
            if cli:
                workspace = root / "console fixture"
                path = workspace / "node_modules/playwright/cli.js"
                path.parent.mkdir(parents=True)
                path.write_text(
                    "require('node:assert').deepStrictEqual(process.argv.slice(2), "
                    "['install-deps', '--dry-run', 'chromium']);\n"
                    f"console.log({json.dumps(cli[1])}); process.exitCode = {cli[0]};"
                )
                command.append(str(workspace))
            result = subprocess.run(
                command,
                env={
                    **os.environ,
                    "PATH": str(root) + os.pathsep + os.environ["PATH"],
                    "APT_DOWNLOAD_SECONDS": budget,
                    "BLOCK": block,
                    "GITHUB_OUTPUT": str(output),
                    "SETUP_CALLS": str(calls),
                    "FAIL_COMMAND": fail_command,
                },
                capture_output=True,
                text=True,
                timeout=10,
            )
            commands = (
                [json.loads(line) for line in calls.read_text().splitlines()]
                if calls.exists()
                else []
            )
            if commands:
                self.assertEqual(
                    commands.pop(0), ["/usr/bin/python3", str(script.parent / "configure.py")]
                )
            result.outputs = output.read_text().splitlines() if output.exists() else []
            return result, commands

    def test_default_libvirt_mode_installs_and_verifies_system_stack(self):
        result, calls = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls[0], ["apt-get", "-o", "Acquire::ForceIPv4=true", "update", "--error-on=any"]
        )
        self.assertIn("libvirt-daemon-system", calls[1])
        self.assertIn("libvirt-clients", calls[1])
        self.assertEqual(
            calls[2:],
            [
                ["systemctl", "start", "libvirtd.socket"],
                ["virsh", "--connect", "qemu:///system", "version"],
            ],
        )

    def test_direct_qemu_mode_prepares_tools_without_system_libvirt(self):
        result, calls = self.run_setup("qemu")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [
                ["apt-get", "-o", "Acquire::ForceIPv4=true", "update", "--error-on=any"],
                [
                    "env",
                    "DEBIAN_FRONTEND=noninteractive",
                    "apt-get",
                    "-o",
                    "Acquire::ForceIPv4=true",
                    "install",
                    "--yes",
                    "--no-install-recommends",
                    "qemu-system-x86",
                    "qemu-utils",
                    "xorriso",
                ],
            ],
        )

    def test_extra_packages_keep_default_apt_transport(self):
        result, calls = self.run_setup("qemu", ipv4="false", extra="build-essential curl python3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], ["apt-get", "update", "--error-on=any"])
        self.assertEqual(calls[1][-3:], ["build-essential", "curl", "python3"])

    def test_download_budget_leaves_installation_offline(self):
        result, calls = self.run_setup("qemu", extra="curl python3", budget="120")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.outputs, ["result=ready"])
        refresh, fetch, install = calls
        self.assertIn("--error-on=any", refresh)
        for command in (refresh, fetch, install):
            self.assertIn("Acquire::ForceIPv4=true", command)
        self.assertIn("--download-only", fetch)
        self.assertIn("--no-download", install)
        self.assertEqual(fetch[fetch.index("install") :], install[install.index("install") :])
        self.assertEqual(install[-2:], ["curl", "python3"])

    def test_only_the_transfers_spend_the_same_deadline(self):
        path = Path(__file__).parents[1] / "actions/setup-ubuntu-mirror/install.py"
        spec = importlib.util.spec_from_file_location("installer", path)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with (
            patch.object(installer.time, "monotonic", side_effect=[0, 87, 300, 320]),
            patch.object(installer, "chromium_packages", return_value=["fonts-unifont"]),
            patch.object(installer.subprocess, "run") as run,
            patch.object(installer, "output") as output,
        ):
            run.return_value.returncode = 0
            installer.install("chromium", "false", "", "120", ".")
            _, refresh, download, install = [call.args[0] for call in run.call_args_list]
            self.assertIn("120.000000s", refresh)
            self.assertIn("33.000000s", download)
            self.assertNotIn("timeout", install)
            output.assert_called_once_with("ready")

    def test_only_download_expiry_requests_another_runner(self):
        for phase in ("update", "--download-only"):
            with self.subTest(phase=phase):
                result, calls = self.run_setup(budget="1", block=phase)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.outputs, ["result=runner-apt-timeout"])
                self.assertIn(phase, calls[-1])
        for phase in ("update", "--download-only", "--no-download"):
            with self.subTest(error=phase):
                result, calls = self.run_setup(budget="120", fail_command=phase)
                self.assertEqual(result.returncode, 19, result.stderr)
                self.assertEqual(result.outputs, [])
                self.assertIn(phase, calls[-1])

    def test_locked_chromium_dependencies_share_the_vm_download(self):
        cli = (1, "Missing system dependencies (2):\n  fonts-unifont\n  libglib2.0-0t64:amd64")
        result, calls = self.run_setup(extra="libvirt-dev", budget="120", cli=cli)
        self.assertEqual(result.returncode, 0, result.stderr)
        refresh, fetch, install, start, verify = calls
        self.assertIn("update", refresh)
        self.assertIn("libvirt-daemon-system", fetch)
        self.assertEqual(fetch[-3:], ["libvirt-dev", "fonts-unifont", "libglib2.0-0t64:amd64"])
        self.assertEqual(install[-3:], fetch[-3:])
        self.assertIn("--no-download", install)
        self.assertIn("systemctl", start)
        self.assertIn("virsh", verify)
        self.assertEqual(result.outputs, ["result=ready"])
        result, calls = self.run_setup("chromium", budget="1", block="--download-only", cli=cli)
        self.assertEqual(result.outputs, ["result=runner-apt-timeout"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("qemu-system-x86", calls[-1])

    def test_browser_without_missing_packages_only_refreshes_indexes(self):
        result, calls = self.run_setup(
            "chromium", budget="120", cli=(0, "All system dependencies are installed.")
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.outputs, ["result=ready"])
        self.assertEqual(len(calls), 1)
        self.assertIn("update", calls[0])

    def test_unrecognized_or_failed_cli_cannot_request_a_retry_or_install(self):
        for cli in [
            (1, "Missing system dependencies (1):\n  --untrusted"),
            (1, "Missing system dependencies (2):\n  curl"),
            (124, "Missing system dependencies (1):\n  curl"),
            (0, ""),
        ]:
            with self.subTest(cli=cli):
                result, calls = self.run_setup("chromium", budget="120", cli=cli)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.outputs, [])
                self.assertEqual(len(calls), 1)

    def test_invalid_package_cannot_change_apt_options(self):
        result, calls = self.run_setup("qemu", extra="--allow-unauthenticated")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_unknown_mode_and_failed_install_cannot_start_daemons(self):
        for mode in ("unknown", "", "QEMU"):
            with self.subTest(mode=mode):
                result, calls = self.run_setup(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])
        for mode in ("qemu", "libvirt"):
            with self.subTest(mode=mode):
                result, calls = self.run_setup(mode, fail_command="install")
                self.assertEqual(result.returncode, 19)
                self.assertEqual(len(calls), 2)

    def test_failed_index_refresh_preserves_exit_and_stops_before_install(self):
        result, calls = self.run_setup(fail_command="update")
        self.assertEqual(result.returncode, 19)
        self.assertEqual(
            calls, [["apt-get", "-o", "Acquire::ForceIPv4=true", "update", "--error-on=any"]]
        )
        (line,) = [line for line in result.stdout.splitlines() if line.startswith("VM_RUNNER ")]
        observation = json.loads(line.removeprefix("VM_RUNNER "))
        self.assertIn("model_name", observation)
        self.assertGreater(observation["affinity_cpus"], 0)
        self.assertIsInstance(observation["kvm_device"], bool)
