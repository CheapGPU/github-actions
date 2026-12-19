"""Power off a disposable QEMU guest through its connected Guest Agent."""

import subprocess


# Retain the clean QEMU exit budget used by the Guest Agent fixtures.
QEMU_EXIT_TIMEOUT_SECONDS = 90


def shutdown_qemu(agent, process):
    """Send powerdown and require a clean QEMU exit."""
    try:
        agent.request("guest-shutdown", mode="powerdown")
    except (EOFError, ConnectionResetError):
        # The Guest Agent does not acknowledge a successful shutdown.
        pass

    try:
        returncode = process.wait(timeout=QEMU_EXIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise TimeoutError(
            f"QEMU did not exit within {QEMU_EXIT_TIMEOUT_SECONDS} seconds after guest shutdown"
        ) from None
    if returncode != 0:
        raise RuntimeError(f"QEMU exited with status {returncode} during guest shutdown")
