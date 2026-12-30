#!/usr/bin/env python3
"""Identify terminal systemd boot failures in a live VM console."""

import argparse
import re
from pathlib import Path

CONTROL_SEQUENCE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
LOCAL_FILESYSTEMS_FAILED = re.compile(
    rb"\[\s*DEPEND\s*\] Dependency failed for local-fs\.target - .+\."
)
BOOT_MOUNT_FAILED = re.compile(
    rb"\[\s*(?:DEPEND|FAILED)\s*\] (?:Dependency failed for|Failed to mount) boot\.mount - .+\."
)
EMERGENCY_TARGET_REACHED = re.compile(rb"\[\s*OK\s*\] Reached target emergency\.target - .+\.")
MANAGER_FAILED = b"[!!!!!!] Failed to start up manager."
PID1_FROZEN = re.compile(rb"(?:\[\s*\d+\.\d+\]\s+)?systemd\[1\]: Freezing execution\.")


def detect_boot_failure(console: Path) -> str | None:
    try:
        stream = console.open("rb")
    except FileNotFoundError:
        return None

    local_filesystems_failed = False
    boot_mount_failed = False
    manager_failed = False
    with stream:
        for raw in stream:
            if not raw.endswith(b"\n"):
                break
            line = CONTROL_SEQUENCE.sub(b"", raw).strip()
            if LOCAL_FILESYSTEMS_FAILED.fullmatch(line):
                local_filesystems_failed = True
            elif BOOT_MOUNT_FAILED.fullmatch(line):
                boot_mount_failed = True
            elif local_filesystems_failed and EMERGENCY_TARGET_REACHED.fullmatch(line):
                return "boot mount failed" if boot_mount_failed else "required filesystem failed"
            elif line == MANAGER_FAILED:
                manager_failed = True
            elif manager_failed and PID1_FROZEN.fullmatch(line):
                return "systemd manager startup failed"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("console", type=Path)
    args = parser.parse_args()
    try:
        reason = detect_boot_failure(args.console)
    except OSError:
        parser.exit(2, "Could not read the VM console for boot failure detection.\n")
    if reason is None:
        return 1
    print(reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
