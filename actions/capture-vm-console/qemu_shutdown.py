"""Bound disposable VM phases and require clean QEMU shutdown."""

import subprocess

# Retain the clean QEMU exit budget used by the Guest Agent fixtures.
QEMU_EXIT_TIMEOUT_SECONDS = 90


class VmPhases:
    """Track observed boundaries on one monotonic clock, inside a hard deadline.

    A reboot starts with the outgoing guest. The caller must observe its restart
    before the new boot can use its full readiness budget. Repeated or stale
    console markers cannot renew a deadline.
    """

    def __init__(self, now, overall_deadline, *, boot_seconds, reboot=False):
        if boot_seconds <= 0 or overall_deadline <= now:
            raise ValueError("Expected positive VM time budgets")
        self.overall_deadline = overall_deadline
        self.boot_seconds = boot_seconds
        self.phase = "reboot" if reboot else "boot"
        self.starts = {self.phase: now}
        self.deadline = min(
            overall_deadline, now + (QEMU_EXIT_TIMEOUT_SECONDS if reboot else boot_seconds)
        )

    def advance(self, phase, now):
        """Record a boundary once. The overall deadline can only shorten a phase."""
        if now >= self.deadline or now < self.starts[self.phase]:
            return False
        if self.phase == "reboot":
            if phase != "boot":
                return False
        elif (
            phase
            not in {
                "boot": ("test", "finalize", "shutdown"),
                "test": ("finalize", "shutdown"),
                "finalize": ("shutdown",),
                "shutdown": (),
            }[self.phase]
        ):
            return False
        self.phase = phase
        self.starts[phase] = now
        self.deadline = self.overall_deadline
        if phase == "boot":
            self.deadline = min(self.deadline, now + self.boot_seconds)
        elif phase in ("finalize", "shutdown"):
            # A script result can precede cloud-init's shutdown request.
            # Bound both waits even when the second marker never arrives.
            self.deadline = min(self.deadline, now + QEMU_EXIT_TIMEOUT_SECONDS)
        return True

    def durations(self, now):
        """Return only observed phases and elapsed seconds, in observation order."""
        boundaries = [*self.starts.values(), now]
        return {
            name: round(boundaries[i + 1] - start, 3)
            for i, (name, start) in enumerate(self.starts.items())
        }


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
