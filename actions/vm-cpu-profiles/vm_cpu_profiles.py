"""Shared CPU configuration and native KVM checks for VM acceptance."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from typing import NamedTuple


QEMU_KVM_MACHINE = 'q35,accel=kvm'
LIBVIRT_CPU_MODE = 'host-passthrough'
NESTED_VM_SKU = 'CheapGPU-Nested-CI'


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


def prepare_nested_memory():
    """Prepare the disposable outer VM immediately before allocating guest RAM."""
    # These controls affect the entire running kernel. Refuse an ordinary VM
    # or runner even if this helper was invoked by root.
    if Path('/sys/class/dmi/id/product_sku').read_text().strip() != NESTED_VM_SKU:
        raise RuntimeError('Memory preparation requires a marked disposable outer VM')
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
    commands.add_parser('prepare-nested-memory')
    domain = commands.add_parser('domain')
    domain.add_argument('identity')
    domain.add_argument('vcpus', type=int)
    args = parser.parse_args()
    if args.command == 'cpu':
        report_cpu(args.layer, args.profile, args.guest_vcpus)
    elif args.command == 'prepare-nested-memory':
        prepare_nested_memory()
    else:
        require_domain(args.identity, args.vcpus)


if __name__ == '__main__':
    main()
