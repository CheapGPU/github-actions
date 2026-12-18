"""Shared CPU configuration and native checks for single-device nested KVM CI."""

import argparse
import json
import os
from pathlib import Path
import subprocess


OUTER_VCPUS = 2
INNER_VCPUS = 1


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


def report_cpu(layer, guest_vcpus):
    print('KVM_CPU ' + json.dumps({
        'layer': layer,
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
    cpu.add_argument('guest_vcpus', type=int)
    domain = commands.add_parser('domain')
    domain.add_argument('identity')
    domain.add_argument('vcpus', type=int)
    args = parser.parse_args()
    if args.command == 'cpu':
        report_cpu(args.layer, args.guest_vcpus)
    else:
        require_domain(args.identity, args.vcpus)


if __name__ == '__main__':
    main()
