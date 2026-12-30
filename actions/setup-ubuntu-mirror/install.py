"""Bound APT transfers on disposable runners, leaving dpkg outside the timer."""

import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path


def chromium_packages(directory):
    # Run the locked CLI as the workspace user against the refreshed indexes.
    report = subprocess.run(
        ["node", "node_modules/playwright/cli.js", "install-deps", "--dry-run", "chromium"],
        cwd=directory,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    lines = report.stdout.splitlines()
    if report.returncode == 0 and lines == ["All system dependencies are installed."]:
        return []
    names = lines[1:]
    if (
        report.returncode != 1
        or not names
        or lines[0] != f"Missing system dependencies ({len(names)}):"
        or not all(
            re.fullmatch(r"  [a-z0-9][a-z0-9.+-]*[a-z0-9](?::amd64)?", name) for name in names
        )
    ):
        raise SystemExit("Cannot resolve Chromium dependencies from the locked Playwright CLI.")
    return [name.strip() for name in names]


def run(*command):
    status = subprocess.run(command).returncode
    if status:
        sys.exit(status)


def output(result):
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print(f"result={result}", file=stream)
    elif result != "ready":
        sys.exit("Runner APT deadline exceeded.")


def install(mode, ipv4, extra, seconds, directory=""):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        sys.exit("Expected an x86-64 Linux runner.")
    if mode not in ("libvirt", "qemu") and not (mode == "chromium" and directory):
        sys.exit("Invalid runner package mode.")
    if ipv4 not in ("true", "false"):
        sys.exit("force-ipv4 must be true or false.")
    if seconds or directory:
        if not re.fullmatch("[1-9][0-9]*", seconds):
            sys.exit("Expected a positive APT download budget.")
    packages = extra.split()
    if "\n" in extra or any(not re.fullmatch("[a-z0-9][a-z0-9+.-]*", p) for p in packages):
        sys.exit("Invalid extra APT package name.")
    root = Path(__file__).parent
    if mode != "chromium":
        run("/usr/bin/python3", "-I", root.parent / "vm-cpu-profiles/vm_cpu_profiles.py", "runner")
        tools = ["qemu-system-x86", "qemu-utils", "xorriso"]
        if mode == "libvirt":
            tools.extend(["libvirt-daemon-system", "libvirt-clients"])
        packages = tools + packages
    run("sudo", "/usr/bin/python3", root / "configure.py")
    apt = ["apt-get"]
    if ipv4 == "true":
        apt.extend(["-o", "Acquire::ForceIPv4=true"])
    remaining = int(seconds or 0)

    def fetch(*args):
        nonlocal remaining
        # APT's transport timeout doesn't bound a transfer that keeps making progress.
        start = time.monotonic()
        if remaining > 0.000001:
            status = subprocess.run(
                ["sudo", "timeout", "--kill-after=10s", f"{remaining:.6f}s", *apt, *args]
            ).returncode
            remaining -= time.monotonic() - start
            if status == 0:
                return True
            if status != 124:
                sys.exit(status)
        print(f"::warning::Runner APT downloads exceeded {seconds}s before installation.")
        output("runner-apt-timeout")
        return False

    if seconds:
        if not fetch("update", "--error-on=any"):
            return
        if directory:
            packages.extend(chromium_packages(directory))
    else:
        run("sudo", *apt, "update", "--error-on=any")
    if packages:
        args = ["install", "--yes", "--no-install-recommends", *packages]
        if seconds:
            if not fetch("--download-only", *args):
                return
            apt.append("--no-download")
        run("sudo", "env", "DEBIAN_FRONTEND=noninteractive", *apt, *args)
    if mode == "libvirt":
        run("sudo", "systemctl", "start", "libvirtd.socket")
        run("sudo", "virsh", "--connect", "qemu:///system", "version")
    output("ready")


if __name__ == "__main__":
    install(*sys.argv[1:])
