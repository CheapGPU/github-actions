import runpy
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock

module = runpy.run_path(
    str(Path(__file__).parents[1] / "actions/capture-vm-console/qemu_shutdown.py")
)
shutdown_qemu = module["shutdown_qemu"]
VmPhases = module["VmPhases"]


class VmPhaseTests(unittest.TestCase):
    def test_warm_restart_has_a_separate_bound_and_cannot_renew_readiness(self):
        timer = VmPhases(10, 400, boot_seconds=300, reboot=True)
        self.assertEqual(timer.deadline, 100)
        self.assertFalse(timer.advance("test", 20))
        self.assertTrue(timer.advance("boot", 78))
        self.assertFalse(timer.advance("boot", 100))
        self.assertEqual(timer.deadline, 378)
        self.assertEqual(timer.durations(210), {"reboot": 68, "boot": 132})

    def test_late_markers_cannot_resurrect_a_timed_out_guest(self):
        for reboot in (False, True):
            timer = VmPhases(0, 900, boot_seconds=300, reboot=reboot)
            deadline = 90 if reboot else 300
            self.assertFalse(timer.advance("boot" if reboot else "test", deadline))
            self.assertEqual(timer.deadline, deadline)

    def test_long_test_then_distinct_finalization_and_shutdown(self):
        timer = VmPhases(0, 5040, boot_seconds=300)
        self.assertTrue(timer.advance("test", 40))
        self.assertEqual(timer.deadline, 5040)
        self.assertTrue(timer.advance("finalize", 836))
        self.assertFalse(timer.advance("finalize", 900))
        self.assertEqual(timer.deadline, 926)
        self.assertTrue(timer.advance("shutdown", 837))
        self.assertFalse(timer.advance("test", 840))
        self.assertFalse(timer.advance("shutdown", 850))
        self.assertEqual(timer.deadline, 927)
        self.assertEqual(
            timer.durations(839), {"boot": 40, "test": 796, "finalize": 1, "shutdown": 2}
        )

    def test_missing_intermediate_markers_still_respect_the_original_limit(self):
        timer = VmPhases(0, 100, boot_seconds=300)
        self.assertTrue(timer.advance("shutdown", 80))
        self.assertEqual(timer.deadline, 100)
        self.assertEqual(timer.durations(100), {"boot": 80, "shutdown": 20})


class QemuShutdownTests(unittest.TestCase):
    def test_accepts_agent_disconnect_only_with_clean_qemu_exit(self):
        for disconnected in (EOFError, ConnectionResetError):
            with self.subTest(disconnected=disconnected):
                agent = Mock()
                agent.request.side_effect = disconnected
                process = Mock()
                process.wait.return_value = 0

                shutdown_qemu(agent, process)

                agent.request.assert_called_once_with("guest-shutdown", mode="powerdown")
                process.wait.assert_called_once_with(timeout=90)

    def test_preserves_agent_rejection(self):
        agent = Mock()
        agent.request.side_effect = RuntimeError("Guest Agent rejected guest-shutdown")
        process = Mock()

        with self.assertRaisesRegex(RuntimeError, "Guest Agent rejected guest-shutdown"):
            shutdown_qemu(agent, process)

        process.wait.assert_not_called()

    def test_reports_exit_failure_and_timeout(self):
        agent = Mock()
        agent.request.side_effect = EOFError
        process = Mock()
        process.wait.return_value = -15

        with self.assertRaisesRegex(RuntimeError, "exited with status -15"):
            shutdown_qemu(agent, process)

        process.wait.side_effect = subprocess.TimeoutExpired(["qemu"], 90)
        with self.assertRaisesRegex(TimeoutError, "did not exit within 90 seconds"):
            shutdown_qemu(agent, process)
