#!/usr/bin/env python3
"""Identify a terminal systemd filesystem failure in a live VM console."""

import argparse
from pathlib import Path
import re


CONTROL_SEQUENCE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
LOCAL_FILESYSTEMS_FAILED = re.compile(rb"\[\s*DEPEND\s*\] Dependency failed for local-fs\.target - .+\.")
BOOT_MOUNT_FAILED = re.compile(rb"\[\s*(?:DEPEND|FAILED)\s*\] (?:Dependency failed for|Failed to mount) boot\.mount - .+\.")
EMERGENCY_TARGET_REACHED = re.compile(rb"\[\s*OK\s*\] Reached target emergency\.target - .+\.")


def detect_boot_failure(console: Path) -> str | None:
    try:
        stream = console.open("rb")
    except FileNotFoundError:
        return None

    local_filesystems_failed = False
    boot_mount_failed = False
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
