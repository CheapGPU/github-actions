"""Shared VM acceptance profiles and native KVM checks."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import NamedTuple
import xml.etree.ElementTree as ET


QEMU_KVM_MACHINE = 'q35,accel=kvm'
LIBVIRT_CPU_MODE = 'host-passthrough'
NESTED_VM_SKU = 'CheapGPU-Nested-CI'
MEMORY_HOOK = Path('/etc/libvirt/hooks/qemu.d/40-nested-ci-memory')


def _wait_online_dropin(contents):
    # SMBIOS type 11 carries a single string. Encode the multiline drop-in so
    # both QEMU and libvirt deliver it unchanged to systemd-debug-generator.
    return ('io.systemd.credential.binary:systemd.unit-dropin.systemd-networkd-wait-online.service='
            + base64.b64encode(contents.encode('ascii')).decode('ascii'))


# Restricted networks need an address for forwarded peers but supply no DNS.
# Replace Netplan's DNS check while keeping the service and its failure status.
IPV4_WAIT_CREDENTIAL = _wait_online_dropin(
    '[Service]\n'
    'ExecStart=\n'
    'ExecStart=/usr/lib/systemd/systemd-networkd-wait-online --ipv4 -o routable\n'
)
# With no NIC the stock wait can only time out. Skip it for this VM boot
# without replacing the vendor unit with an empty unit file.
NO_NIC_WAIT_CREDENTIAL = _wait_online_dropin('[Unit]\nConditionVirtualization=!vm\n')


# On short-lived Ubuntu test disks, a missed daily run can catch up during
# shutdown. Leave the services available for deliberate package operations.
_APT_TIMERS = ('apt-daily.timer', 'apt-daily-upgrade.timer')
MASK_APT_TIMERS = ['systemctl', 'mask', '--now', *_APT_TIMERS]
# cloud-init can continue after bootcmd fails. Check the effective state
# before accepting a boot, including on restored test disks.
CHECK_APT_TIMERS = f"""for timer in {' '.join(_APT_TIMERS)}; do
    if [ "$(systemctl show -P LoadState "$timer")" != masked ] ||
       [ "$(systemctl show -P ActiveState "$timer")" != inactive ]; then
        echo "Expected $timer to be masked and inactive" >&2
        exit 1
    fi
done
"""


class CpuProfile(NamedTuple):
    vcpus: int
    inner_vcpus: int | None = None
    qemu_cpu: str = 'host'


PROFILES = {
    'direct': CpuProfile(2),
    'nested': CpuProfile(2, inner_vcpus=1),
}


def select_profile(name, *, vcpus=None, virtual_gpu=False):
    """Select the direct or outer KVM CPU model and guest size."""
    profile = PROFILES[name]
    if virtual_gpu:
        # Linux can issue one trapped BAR write per byte when filling GPU
        # page tables. Prefer wide stores. AMD Linux also derives FSRS from FSRM.
        profile = profile._replace(qemu_cpu='host,fsrm=off,fsrs=off')
    if vcpus is None:
        return profile
    if type(vcpus) is not int or vcpus < 1:
        raise ValueError('Guest vCPU count must be a positive integer')
    return profile._replace(vcpus=vcpus)


def require_disposable_outer():
    # These controls affect the entire running kernel. Refuse an ordinary VM
    # or runner even if this helper was invoked by root.
    if Path('/sys/class/dmi/id/product_sku').read_text().strip() != NESTED_VM_SKU:
        raise RuntimeError('Memory preparation requires a marked disposable outer VM')


def install_nested_memory_hook():
    """Install before the disposable guest's first libvirtd startup."""
    require_disposable_outer()
    MEMORY_HOOK.parent.mkdir(parents=True, exist_ok=True)
    # libvirt chains hook stdout as domain XML. Leave it untouched and never
    # invoke virsh from inside the synchronous hook.
    with MEMORY_HOOK.open('x') as hook:
        hook.write('#!/bin/sh\n'
                   '[ "$2" = prepare ] && [ "$3" = begin ] || exit 0\n'
                   f'exec /usr/bin/python3 -I {shlex.quote(str(Path(__file__).resolve()))} prepare-nested-memory\n')
    MEMORY_HOOK.chmod(0o755)


def prepare_nested_memory(domain):
    """Run at libvirt prepare/begin, only for domains with PCI passthrough."""
    if ET.parse(domain).find("./devices/hostdev[@type='pci']") is None:
        return
    require_disposable_outer()
    # Image preparation leaves cached files competing with large contiguous
    # allocations. Reclaim clean file pages before VFIO pins the guest RAM.
    os.sync()
    Path('/proc/sys/vm/drop_caches').write_text('1')
    Path('/proc/sys/vm/compact_memory').write_text('1')


def cpu_limits(membership=Path('/proc/self/cgroup'), root=Path('/sys/fs/cgroup')):
    """Read CPU bandwidth limits from this process's cgroup and its ancestors."""
    for line in membership.read_text().splitlines():
        if not line.startswith('0::'):
            continue
        group = (root / line[3:].lstrip('/')).resolve()
        if not group.is_relative_to(root):
            return None
        limits = []
        for path in (group, *group.parents):
            if not path.is_relative_to(root):
                break
            try:
                limits.append((path / 'cpu.max').read_text().strip())
            except FileNotFoundError:
                # The controller is optional at any level and absent at the root.
                continue
        return limits
    return None


def report_cpu(layer, profile, guest_vcpus):
    print('KVM_CPU ' + json.dumps({
        'layer': layer,
        'profile': profile,
        'affinity_cpus': len(os.sched_getaffinity(0)),
        'cpu_max': cpu_limits(),
        'requested_guest_vcpus': guest_vcpus,
    }), flush=True)


def cpu_identity():
    """Read only the runner-visible identity from the native CPU inventory."""
    identity = {'vendor': None, 'model_name': None}
    try:
        result = subprocess.run(['lscpu', '--json', '--hierarchic=never'], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={**os.environ, 'LC_ALL': 'C'}, timeout=3)
        rows = json.loads(result.stdout)['lscpu']
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        return identity
    if not isinstance(rows, list):
        return identity

    values = {row['field']: row.get('data') for row in rows
              if isinstance(row, dict) and isinstance(row.get('field'), str)}
    fields = {'Vendor ID:': ('vendor', r'[A-Za-z0-9]{1,20}'),
              'Model name:': ('model_name', r'[A-Za-z0-9][A-Za-z0-9 .@(),_+-]{0,110}')}
    for label, (key, pattern) in fields.items():
        value = values.get(label)
        if isinstance(value, str) and re.fullmatch(pattern, value):
            identity[key] = value
    return identity


def report_runner():
    """Record observations before package setup or VM launch can fail."""
    try:
        limits = cpu_limits()
    except OSError:
        limits = None
    kvm = Path('/dev/kvm')
    print('VM_RUNNER ' + json.dumps({
        **cpu_identity(),
        'kernel': os.uname().release,
        'affinity_cpus': len(os.sched_getaffinity(0)),
        'cpu_max': limits,
        'kvm_device': kvm.is_char_device(),
        'kvm_access': os.access(kvm, os.R_OK | os.W_OK),
    }), flush=True)


def require_domain(identity, vcpus):
    def query(command):
        result = subprocess.run(
            ['virsh', '--connect', 'qemu:///system', 'qemu-monitor-command',
             identity, json.dumps({'execute': command})],
            check=True, stdout=subprocess.PIPE, text=True, timeout=30,
        )
        return json.loads(result.stdout)['return']

    accelerator = query('query-accelerators')['enabled']
    if accelerator != 'kvm':
        raise RuntimeError(f'Domain {identity} uses {accelerator}, expected KVM')
    actual = len(query('query-cpus-fast'))
    if actual != vcpus:
        raise RuntimeError(f'Domain {identity} has {actual} vCPUs, expected {vcpus}')
    print(f'KVM_DOMAIN name={identity} accelerator=kvm vcpus={actual}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    cpu = commands.add_parser('cpu')
    cpu.add_argument('layer', choices=('runner', 'outer'))
    cpu.add_argument('profile', choices=PROFILES)
    cpu.add_argument('guest_vcpus', type=int)
    commands.add_parser('runner')
    commands.add_parser('install-nested-memory-hook')
    commands.add_parser('prepare-nested-memory')
    domain = commands.add_parser('domain')
    domain.add_argument('identity')
    domain.add_argument('vcpus', type=int)
    args = parser.parse_args()
    if args.command == 'cpu':
        report_cpu(args.layer, args.profile, args.guest_vcpus)
    elif args.command == 'runner':
        report_runner()
    elif args.command == 'install-nested-memory-hook':
        install_nested_memory_hook()
    elif args.command == 'prepare-nested-memory':
        prepare_nested_memory(sys.stdin.buffer)
    else:
        require_domain(args.identity, args.vcpus)


if __name__ == '__main__':
    main()
