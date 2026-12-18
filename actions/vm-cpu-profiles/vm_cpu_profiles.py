"""Shared CPU configuration and native KVM checks for VM acceptance."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from typing import NamedTuple


QEMU_KVM_MACHINE = 'q35,accel=kvm'
LIBVIRT_CPU_MODE = 'host-passthrough'


class CpuProfile(NamedTuple):
    vcpus: int
    inner_vcpus: int | None = None
    qemu_cpu: str = 'host'


FIXED_PROFILES = {
    'direct': CpuProfile(2),
    'nested-vfio': CpuProfile(2, inner_vcpus=1),
    # Fabric guests write page tables through trapped BARs. Use wide stores.
    'fabric': CpuProfile(4, qemu_cpu='host,fsrm=off,fsrs=off'),
    'supplier': CpuProfile(2),
    'libvirt-fixture': CpuProfile(1),
}


def select_profile(name):
    if name == 'image-validation':
        return CpuProfile(len(os.sched_getaffinity(0)))
    if name == 'rental-tailscale':
        return CpuProfile(min(2, len(os.sched_getaffinity(0))))
    return FIXED_PROFILES[name]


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
    cpu.add_argument('profile')
    cpu.add_argument('guest_vcpus', type=int)
    domain = commands.add_parser('domain')
    domain.add_argument('identity')
    domain.add_argument('vcpus', type=int)
    args = parser.parse_args()
    if args.command == 'cpu':
        report_cpu(args.layer, args.profile, args.guest_vcpus)
    else:
        require_domain(args.identity, args.vcpus)


if __name__ == '__main__':
    main()
