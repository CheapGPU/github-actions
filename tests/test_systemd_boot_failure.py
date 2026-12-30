import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DETECTOR = (
    Path(__file__).resolve().parents[1] / "actions/capture-vm-console/systemd_boot_failure.py"
)
BOOT_MOUNT = b"\x1b[K[\x1b[0;1;38:5:185mDEPEND\x1b[0m] Dependency failed for \x1b[0;1;39mboot.mount\x1b[0m - /boot.\r\n"
LOCAL_FILESYSTEMS = b"[DEPEND] Dependency failed for local-fs.target - Local File Systems.\r\n"
EMERGENCY = b"[\x1b[0;32m  OK  \x1b[0m] Reached target \x1b[0;1;39memergency.target\x1b[0m - Emergency Mode.\r\n"
MANAGER_FAILURE = b"[\x1b[0;1;31m!!!!!!\x1b[0m] Failed to start up manager.\r\n"
FREEZE = b"[  332.184963] systemd[1]: Freezing execution.\r\n"


class SystemdBootFailureTests(unittest.TestCase):
    def check_console(self, serial):
        with tempfile.TemporaryDirectory() as directory:
            console = Path(directory) / "serial.log"
            if serial is not None:
                console.write_bytes(serial)
            return subprocess.run(
                [sys.executable, DETECTOR, console], capture_output=True, text=True
            )

    def test_required_filesystem_failure_reports_a_fixed_reason(self):
        result = self.check_console(BOOT_MOUNT + LOCAL_FILESYSTEMS + EMERGENCY)
        self.assertEqual((result.returncode, result.stdout), (0, "boot mount failed\n"))
        result = self.check_console(LOCAL_FILESYSTEMS + EMERGENCY)
        self.assertEqual((result.returncode, result.stdout), (0, "required filesystem failed\n"))

    def test_manager_startup_failure_requires_pid_one_to_freeze(self):
        result = self.check_console(MANAGER_FAILURE + FREEZE)
        self.assertEqual(
            (result.returncode, result.stdout), (0, "systemd manager startup failed\n")
        )

    def test_an_incomplete_or_nonterminal_boot_keeps_waiting(self):
        device_wait = b"[ TIME ] Timed out waiting for device dev-ttyS0.device - /dev/ttyS0.\n"
        for serial in (
            None,
            device_wait + b"[  OK  ] Reached target multi-user.target - Multi-User System.\n",
            BOOT_MOUNT + LOCAL_FILESYSTEMS,
            BOOT_MOUNT + LOCAL_FILESYSTEMS + EMERGENCY.rstrip(),
            EMERGENCY,
            MANAGER_FAILURE + FREEZE.rstrip(),
            FREEZE + MANAGER_FAILURE,
            MANAGER_FAILURE + FREEZE.replace(b"[1]", b"[42]"),
            b"some process printed " + LOCAL_FILESYSTEMS + EMERGENCY,
        ):
            with self.subTest(serial=serial):
                result = self.check_console(serial)
                self.assertEqual((result.returncode, result.stdout), (1, ""))
