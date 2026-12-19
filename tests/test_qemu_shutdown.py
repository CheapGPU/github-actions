import runpy
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock


shutdown_qemu = runpy.run_path(
    str(Path(__file__).parents[1] / "actions/capture-vm-console/qemu_shutdown.py")
)["shutdown_qemu"]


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
