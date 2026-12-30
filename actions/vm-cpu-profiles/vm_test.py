"""Prepare and supervise disposable QEMU and libvirt test guests."""

import base64
import json
import os
import select
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

# On short-lived Ubuntu test disks, a missed daily run can catch up during
# shutdown. Leave the services available for deliberate package operations.
_APT_TIMERS = ("apt-daily.timer", "apt-daily-upgrade.timer")
MASK_APT_TIMERS = ["systemctl", "mask", "--now", *_APT_TIMERS]
# cloud-init can continue after bootcmd fails. Check the effective state
# before accepting a boot, including on restored test disks.
CHECK_APT_TIMERS = f"""for timer in {" ".join(_APT_TIMERS)}; do
    if [ "$(systemctl show -P LoadState "$timer")" != masked ] ||
       [ "$(systemctl show -P ActiveState "$timer")" != inactive ]; then
        echo "Expected $timer to be masked and inactive" >&2
        exit 1
    fi
done
"""


def overlay(base, target, *, size=None):
    """Only write to a new test disk. Preserve the caller's base and capacity."""
    if os.path.lexists(target):
        raise FileExistsError(target)
    command = [
        "qemu-img",
        "create",
        "-q",
        "-f",
        "qcow2",
        "-F",
        "qcow2",
        "-b",
        str(Path(base).resolve()),
        str(target),
    ]
    if size:
        command.append(size)
    subprocess.run(command, check=True, timeout=60)


def seed_iso(
    directory, output, instance, *, config, hostname=None, network=None, payload=(), builder=False
):
    """Write a NoCloud seed. payload=None includes a dedicated staging tree."""
    data = dict(config)
    if not builder:
        # Apply on every boot, even on a restored or reused test overlay.
        data["bootcmd"] = [MASK_APT_TIMERS, *data.get("bootcmd", ())]
    if not instance or any(c.isspace() or c in "\\/:#" for c in instance):
        raise ValueError("An explicit NoCloud instance identity is required")
    meta = {"instance-id": instance}
    if hostname:
        meta["local-hostname"] = hostname
    (directory / "meta-data").write_text(json.dumps(meta) + "\n")
    (directory / "user-data").write_text("#cloud-config\n" + json.dumps(data) + "\n")
    files = ["user-data", "meta-data"]
    if network is not None:
        content = network if isinstance(network, str) else json.dumps(network) + "\n"
        (directory / "network-config").write_text(content)
        files.append("network-config")
    # Staged trees can include an inner seed. Never include sibling disks
    # from a working directory when the caller selected individual files.
    inputs = ["."] if payload is None else [*files, *payload]
    subprocess.run(
        [
            "xorriso",
            "-as",
            "mkisofs",
            "-quiet",
            "-volid",
            "cidata",
            "-joliet",
            "-rock",
            "-output",
            str(output.resolve()),
            *inputs,
        ],
        cwd=directory,
        check=True,
        timeout=60,
        capture_output=True,
    )
    return output


def checked(command):
    """Isolate exit so a failed preflight still reaches the result reporter."""
    return f"(\n{CHECK_APT_TIMERS}{command}\n)"


def serial_test(command, *, result, poweroff, started=None):
    """Run one payload and let cloud-final request poweroff, even on failure."""
    commands = []
    if started:
        commands.append(f"printf '\\n{started}\\n' >/dev/ttyS0 || true")
    commands.append(
        f"{checked('exec ' + command)}; rc=$?; printf '\\n{result}=%s\\n' \"$rc\" >/dev/ttyS0"
    )
    return {
        "runcmd": commands,
        "power_state": {
            "mode": "poweroff",
            "condition": ["sh", "-c", f"printf '\\n{poweroff}\\n' >/dev/ttyS0 || true"],
        },
        # cloud-final already forwards stdout to the console.
        "output": {"all": "| tee -a /var/log/cloud-init-output.log"},
    }


def user_network(profiles, *, nic, restricted=False):
    """Keep the network wait policy coupled to the configured link."""
    if nic == "none":
        return ["-nic", "none", "-smbios", "type=11,value=" + profiles["NO_NIC_WAIT_CREDENTIAL"]]
    args = ["-nic", nic]
    if restricted:
        args += ["-smbios", "type=11,value=" + profiles["IPV4_WAIT_CREDENTIAL"]]
    return args


def qemu_command(
    machine,
    profile,
    *,
    memory,
    disk,
    seed,
    serial,
    network,
    disk_options="",
    devices=(),
    system_disk=None,
    defaults=False,
):
    command = [
        "qemu-system-x86_64",
        "-machine",
        machine,
        "-cpu",
        profile.qemu_cpu,
        "-smp",
        str(profile.vcpus),
        "-m",
        memory,
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        serial,
    ]
    if not defaults:
        command.append("-nodefaults")
    command.extend(system_disk or ["-drive", f"file={disk},if=virtio,format=qcow2{disk_options}"])
    command += ["-drive", f"file={seed},if=virtio,format=raw,readonly=on", *network, *devices]
    return command


def record_failure(role, stage, error, **details):
    path = os.environ.get("VM_FIRST_FAILURE_LOG")
    if not path:
        return
    record = {"role": role, "stage": stage, "error": str(error), **details}
    if isinstance(error, Exception):
        record["type"] = type(error).__name__
    try:
        with Path(path).open("x", encoding="utf-8") as output:
            output.write(json.dumps(record) + "\n")
    except FileExistsError:
        pass
    except OSError as failure:
        print(f"Could not capture the first VM failure (errno={failure.errno}).", file=sys.stderr)


@contextmanager
def managed_process(command, *, role, stage, grace=10, **options):
    try:
        process = subprocess.Popen(command, **options)
    except OSError as error:
        record_failure(role, stage, error)
        raise
    with process as running:
        try:
            yield running
        except Exception as error:
            record_failure(role, stage, error)
            raise
        finally:
            if running.poll() is None:
                running.terminate()
                try:
                    running.wait(timeout=grace)
                except subprocess.TimeoutExpired:
                    running.kill()
                    running.wait()


class ProbeDeadline(RuntimeError):
    """The requested state was not observed within the test budget."""


def wait_for(description, check, *, timeout, report=None, interval=0.5):
    deadline = time.monotonic() + timeout
    next_report = time.monotonic()
    while time.monotonic() < deadline:
        value = check()
        now = time.monotonic()
        if now >= deadline:
            break
        if value:
            return value
        if report and now >= next_report:
            report()
            next_report = now + 60
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
    raise ProbeDeadline("Timed out waiting for " + description)


def start_domain(virsh, identity, require_domain, vcpus, *, paused=False):
    started = time.monotonic()
    # A short-lived PCI probe can finish before verification unless paused.
    virsh("start", identity, *(["--paused"] if paused else []))
    require_domain(identity, vcpus)
    if paused:
        virsh("resume", identity)
    return started


def remove_domain(virsh, identity):
    state = virsh("domstate", identity).strip()
    if state != "shut off":
        virsh("destroy", identity)
    virsh("undefine", identity)


class GuestAgent:
    def __init__(self, connection, reader):
        self.connection = connection
        self.reader = reader

    def request(self, name, **arguments):
        self.send_request(name, **arguments)
        return self.read_response(name)

    def send_request(self, name, **arguments):
        self.connection.sendall(
            json.dumps({"execute": name, "arguments": arguments}).encode() + b"\n"
        )

    def read_response(self, name):
        line = self.reader.readline()
        if not line:
            raise EOFError(f"Guest agent disconnected during {name}")
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(f"Guest Agent rejected {name}")
        return response["return"]

    def synchronize(self, deadline, console, detect_boot_failure):
        # Send one request and watch the serial output while the agent starts.
        self.send_request("guest-sync", id=1)
        while True:
            if failure := detect_boot_failure(console):
                raise RuntimeError(f"VM boot failed ({failure}). See the captured serial console.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for QEMU Guest Agent synchronization")
            if select.select([self.connection], [], [], min(1, remaining))[0]:
                break

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for QEMU Guest Agent synchronization")
        self.connection.settimeout(remaining)
        if self.read_response("guest-sync") != 1:
            raise RuntimeError("Unexpected QEMU Guest Agent synchronization ID")

    def execute(self, path, *args, timeout=60, input_data=None):
        request = {"capture-output": True}
        if input_data is not None:
            request["input-data"] = base64.b64encode(input_data).decode()
        pid = self.request("guest-exec", path=path, arg=args, **request)["pid"]
        deadline = time.monotonic() + timeout
        poll_interval = 0.1
        while time.monotonic() < deadline:
            status = self.request("guest-exec-status", pid=pid)
            if status["exited"]:
                if (
                    status.get("exitcode") != 0
                    or status.get("out-truncated")
                    or status.get("err-truncated")
                ):
                    # Never expose guest inputs, command arguments or output in diagnostics.
                    raise RuntimeError(f"Guest command {path} failed: {status.get('exitcode')}")
                return base64.b64decode(status.get("out-data", "")).decode()
            time.sleep(poll_interval)
            poll_interval = min(poll_interval * 2, 1)
        raise RuntimeError(f"Timed out running {path} in the guest")


def check_agent_boot(agent, *, immutable_seed=False):
    if immutable_seed:
        # An immutable seed cannot carry bootcmd. QGA can connect after
        # timers.target. Masking an active timer first can leave it failed.
        agent.execute("/usr/bin/systemctl", "stop", *_APT_TIMERS)
        agent.execute("/usr/bin/systemctl", *MASK_APT_TIMERS[1:])
    agent.execute("/usr/bin/cloud-init", "status", "--wait", "--long", timeout=180)
    agent.execute("/bin/sh", "-ec", CHECK_APT_TIMERS)


@contextmanager
def agent_vm(
    command,
    *,
    path,
    console,
    detect_failure,
    stage,
    timeout,
    immutable_seed=False,
    builder=False,
    **options,
):
    """Synchronize once and yield a ready guest within the original boot budget."""
    if immutable_seed and builder:
        raise ValueError("A builder cannot be a rental test")
    # The process can have a different working directory than the controller.
    address = os.path.relpath(path, options.get("cwd"))
    command = [
        *command,
        "-chardev",
        f"socket,id=qga,path={address},server=on,wait=off",
        "-device",
        "virtio-serial",
        "-device",
        "virtserialport,chardev=qga,name=org.qemu.guest_agent.0",
    ]
    with (
        managed_process(command, role="guest", stage=stage, **options) as process,
        socket.socket(socket.AF_UNIX) as connection,
    ):
        deadline = time.monotonic() + timeout
        connection.settimeout(2)

        def connect():
            if process.poll() is not None:
                raise RuntimeError(f"QEMU exited before its agent appeared. See {console}")
            try:
                connection.connect(os.path.relpath(path))
            except (FileNotFoundError, ConnectionRefusedError):
                return False
            return True

        wait_for("Guest Agent socket", connect, timeout=deadline - time.monotonic(), interval=1)
        with connection.makefile("rb") as reader:
            agent = GuestAgent(connection, reader)
            agent.synchronize(deadline, console, detect_failure)
            connection.settimeout(30)
            if not builder:
                check_agent_boot(agent, immutable_seed=immutable_seed)
            yield agent, process
