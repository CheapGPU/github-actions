import importlib.util
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location(
    "vm_test", Path(__file__).parents[1] / "actions/vm-cpu-profiles/vm_test.py"
)
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)


class GuestBootTests(unittest.TestCase):
    def setUp(self):
        client, server = socket.socketpair()
        self.enterContext(client)
        self.server = self.enterContext(server)
        self.server.settimeout(1)
        self.agent = vm.GuestAgent(client, self.enterContext(client.makefile("rb")))
        self.console = Path("serial.log")

    def test_reports_a_terminal_boot_failure_before_the_agent_replies(self):
        with self.assertRaisesRegex(RuntimeError, r"VM boot failed \(boot mount failed\)"):
            self.agent.synchronize(
                time.monotonic() + 1, self.console, lambda _: "boot mount failed"
            )

    def test_accepts_a_guest_agent_reply_after_waiting(self):
        checks = 0

        def check_console(console):
            nonlocal checks
            self.assertEqual(console, self.console)
            checks += 1
            if checks == 2:
                line = self.server.recv(1024)
                self.assertEqual(
                    json.loads(line), {"execute": "guest-sync", "arguments": {"id": 1}}
                )
                self.server.sendall(b'{"return": 1}\n')
            return None

        self.agent.synchronize(time.monotonic() + 5, self.console, check_console)

    def test_still_times_out_without_a_boot_failure_or_agent_reply(self):
        with self.assertRaisesRegex(TimeoutError, "QEMU Guest Agent synchronization"):
            self.agent.synchronize(time.monotonic(), self.console, lambda _: None)

    def test_first_guest_failure_is_available_before_cleanup(self):
        command = MagicMock()
        process = command.__enter__.return_value
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "first-failure.log"
            original = {
                "role": "guest",
                "stage": "second-boot",
                "error": "the QEMU guest agent did not synchronize",
                "type": "TimeoutError",
            }

            def fail_cleanup():
                self.assertEqual(json.loads(evidence.read_text()), original)
                raise OSError("cleanup failure")

            process.terminate.side_effect = fail_cleanup
            with (
                patch.dict(os.environ, {"VM_FIRST_FAILURE_LOG": str(evidence)}),
                patch.object(vm.subprocess, "Popen", return_value=command),
                self.assertRaisesRegex(OSError, "cleanup failure"),
            ):
                with vm.managed_process(["qemu"], role="guest", stage="second-boot"):
                    raise TimeoutError(original["error"])
            self.assertEqual(json.loads(evidence.read_text()), original)


class DisposableBootTests(unittest.TestCase):
    def test_disposable_boot_rejects_an_unmasked_or_running_timer(self):
        timers = ("apt-daily.timer", "apt-daily-upgrade.timer")
        self.assertEqual(vm.MASK_APT_TIMERS, ["systemctl", "mask", "--now", *timers])
        # Exercise the guest shell contract without touching host systemd.
        script = (
            """systemctl() {
    case "$3:$4" in
        "$bad") echo unexpected ;;
        LoadState:*) echo masked ;;
        ActiveState:*) echo inactive ;;
        *) return 1 ;;
    esac
}
"""
            + vm.CHECK_APT_TIMERS
            + "echo ready"
        )
        for bad in [
            "",
            *(f"{key}:{timer}" for timer in timers for key in ("LoadState", "ActiveState")),
        ]:
            with self.subTest(bad=bad):
                result = subprocess.run(
                    ["sh", "-c", script],
                    env={"bad": bad},
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, int(bool(bad)), result.stderr)
                self.assertEqual(result.stdout, "" if bad else "ready\n")

    def test_wait_allows_long_boot_but_still_enforces_its_deadline(self):
        now = [0.0]
        reports = []

        def sleep(seconds):
            now[0] += seconds

        with (
            patch.object(vm.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(vm.time, "sleep", side_effect=sleep),
        ):
            self.assertTrue(
                vm.wait_for(
                    "slow boot",
                    lambda: now[0] >= 450,
                    timeout=600,
                    report=lambda: reports.append(now[0]),
                )
            )
            self.assertGreaterEqual(len(reports), 7)
            with self.assertRaisesRegex(RuntimeError, "Timed out waiting for stalled boot"):
                vm.wait_for("stalled boot", lambda: False, timeout=600, report=lambda: None)
            self.assertEqual(now[0], 1050)

    def test_serial_failure_is_reported_and_prevents_the_workload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(vm, "CHECK_APT_TIMERS", "exit 7\n"):
                config = vm.serial_test("touch unexpected", result="RESULT", poweroff="DOWN")
            with patch.object(subprocess, "run"):
                vm.seed_iso(root, root / "seed.iso", "fixture", config=config)
            data = json.loads((root / "user-data").read_text().split("\n", 1)[1])
            self.assertEqual(data["bootcmd"], [vm.MASK_APT_TIMERS])
            script = "\n".join(data["runcmd"]).replace("/dev/ttyS0", "serial")
            subprocess.run(["sh", "-c", script], cwd=root, check=True, timeout=5)
            self.assertEqual((root / "serial").read_text().strip(), "RESULT=7")
            self.assertFalse((root / "unexpected").exists())

    def test_readiness_on_an_immutable_seed_and_a_normal_reboot(self):
        for immutable in (True, False):
            calls = []
            agent = MagicMock()
            agent.execute.side_effect = lambda *args, **kw: calls.append(args)
            vm.check_agent_boot(agent, immutable_seed=immutable)
            self.assertEqual(
                [args[1] for args in calls[:-2]], ["stop", "mask"] if immutable else []
            )
            self.assertEqual(calls[-2][:3], ("/usr/bin/cloud-init", "status", "--wait"))
            self.assertEqual(calls[-1], ("/bin/sh", "-ec", vm.CHECK_APT_TIMERS))

    def test_builder_and_disposable_overlay_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "run"):
            root = Path(tmp)
            data = {"bootcmd": [["echo", "builder"]]}
            vm.seed_iso(root, root / "seed.iso", "builder", config=data, builder=True)
            self.assertEqual(json.loads((root / "user-data").read_text().split("\n", 1)[1]), data)
            vm.seed_iso(root, root / "seed.iso", "test", config=data)
            config = json.loads((root / "user-data").read_text().split("\n", 1)[1])
            self.assertEqual(config["bootcmd"], [vm.MASK_APT_TIMERS, ["echo", "builder"]])
            base = root / "guest.qcow2"
            base.touch()
            with self.assertRaises(FileExistsError):
                vm.overlay(base, base)

    def test_nic_controls_guest_network_wait(self):
        profiles = {"IPV4_WAIT_CREDENTIAL": "ipv4", "NO_NIC_WAIT_CREDENTIAL": "offline"}
        self.assertEqual(
            vm.user_network(profiles, nic="none"),
            ["-nic", "none", "-smbios", "type=11,value=offline"],
        )
        self.assertEqual(vm.user_network(profiles, nic="user"), ["-nic", "user"])
        self.assertEqual(
            vm.user_network(profiles, nic="user,restrict=on", restricted=True),
            ["-nic", "user,restrict=on", "-smbios", "type=11,value=ipv4"],
        )

    def test_paused_domain_is_verified_before_resume_and_cleaned_on_error(self):
        calls = []

        def virsh(*args):
            calls.append(args)
            return "paused"

        def verify(identity, vcpus):
            self.assertEqual((identity, vcpus), ("inner", 2))
            raise RuntimeError("KVM verification failed")

        with self.assertRaisesRegex(RuntimeError, "KVM verification failed"):
            try:
                vm.start_domain(virsh, "inner", verify, 2, paused=True)
            finally:
                vm.remove_domain(virsh, "inner")
        self.assertEqual(
            calls,
            [
                ("start", "inner", "--paused"),
                ("domstate", "inner"),
                ("destroy", "inner"),
                ("undefine", "inner"),
            ],
        )

    def test_late_success_cannot_extend_a_boot_deadline(self):
        with patch.object(vm.time, "monotonic", side_effect=[0, 0, 1, 5]):
            with self.assertRaises(vm.ProbeDeadline):
                vm.wait_for("boot", lambda: True, timeout=5)
