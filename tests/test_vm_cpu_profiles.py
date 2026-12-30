import base64
import configparser
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch


spec = importlib.util.spec_from_file_location(
    'vm_cpu_profiles', Path(__file__).parents[1] / 'actions/vm-cpu-profiles/vm_cpu_profiles.py')
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


class VmCpuProfileTests(unittest.TestCase):
    def test_disposable_boot_rejects_an_unmasked_or_running_timer(self):
        timers = ('apt-daily.timer', 'apt-daily-upgrade.timer')
        self.assertEqual(profile.MASK_APT_TIMERS, ['systemctl', 'mask', '--now', *timers])
        # Exercise the guest shell contract without touching host systemd.
        script = """systemctl() {
    case "$3:$4" in
        "$bad") echo unexpected ;;
        LoadState:*) echo masked ;;
        ActiveState:*) echo inactive ;;
        *) return 1 ;;
    esac
}
""" + profile.CHECK_APT_TIMERS + 'echo ready'
        for bad in ['', *(f'{key}:{timer}' for timer in timers for key in ('LoadState', 'ActiveState'))]:
            with self.subTest(bad=bad):
                result = subprocess.run(['sh', '-c', script], env={'bad': bad},
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, int(bool(bad)), result.stderr)
                self.assertEqual(result.stdout, '' if bad else 'ready\n')

    def test_network_profiles_deliver_distinct_systemd_dropins_over_smbios(self):
        # Check the wire format consumed by systemd, including the repeated
        # ExecStart required to clear earlier wait commands in a drop-in.
        def decode(credential):
            name, payload = credential.split('=', 1)
            self.assertEqual(name, 'io.systemd.credential.binary:systemd.unit-dropin.'
                                   'systemd-networkd-wait-online.service')
            return base64.b64decode(payload, validate=True).decode('ascii')

        isolated = decode(profile.IPV4_WAIT_CREDENTIAL)
        self.assertEqual(isolated.splitlines()[0], '[Service]')
        commands = [line.removeprefix('ExecStart=') for line in isolated.splitlines()
                    if line.startswith('ExecStart=')]
        self.assertEqual(commands, ['', '/usr/lib/systemd/systemd-networkd-wait-online --ipv4 -o routable'])
        offline = configparser.ConfigParser()
        offline.read_string(decode(profile.NO_NIC_WAIT_CREDENTIAL))
        self.assertEqual(offline['Unit']['ConditionVirtualization'], '!vm')

    def test_kvm_topology_defaults_are_independent_of_runner_affinity(self):
        for affinity in ({3}, {0, 1, 2, 3}):
            with patch.object(profile.os, 'sched_getaffinity', return_value=affinity):
                direct = profile.select_profile('direct')
                nested = profile.select_profile('nested')
                self.assertEqual((direct.vcpus, direct.inner_vcpus), (2, None))
                self.assertEqual((nested.vcpus, nested.inner_vcpus), (2, 1))

    def test_explicit_vcpu_count_preserves_the_selected_topology(self):
        for count in (1, 4):
            self.assertEqual(profile.select_profile('direct', vcpus=count).vcpus, count)
        nested = profile.select_profile('nested', vcpus=4)
        self.assertEqual((nested.vcpus, nested.inner_vcpus), (4, 1))
        with self.assertRaisesRegex(ValueError, 'positive integer'):
            profile.select_profile('direct', vcpus=0)

    def test_virtual_gpu_store_policy_preserves_topology_and_plain_host_cpu(self):
        for name, count, inner in (('direct', 4, None), ('nested', None, 1)):
            gpu = profile.select_profile(name, virtual_gpu=True, vcpus=count)
            self.assertEqual((gpu.vcpus, gpu.inner_vcpus), (count or 2, inner))
            self.assertEqual(gpu.qemu_cpu, 'host,fsrm=off,fsrs=off')
            self.assertEqual(profile.select_profile(name).qemu_cpu, 'host')

    def test_memory_preparation_requires_the_disposable_outer_vm(self):
        pci = b'<domain><devices><hostdev type="pci"/></devices></domain>'
        with patch.object(profile.os, 'sync') as sync, \
                patch.object(Path, 'write_text', autospec=True) as write, \
                patch.object(Path, 'read_text', autospec=True) as sku:
            sku.return_value = 'ordinary VM'
            with self.assertRaisesRegex(RuntimeError, 'disposable outer VM'):
                profile.prepare_nested_memory(io.BytesIO(pci))
            with self.assertRaisesRegex(RuntimeError, 'disposable outer VM'):
                profile.install_nested_memory_hook()
            sync.assert_not_called()
            write.assert_not_called()

            sku.return_value = profile.NESTED_VM_SKU + '\n'
            profile.prepare_nested_memory(io.BytesIO(b'<domain><devices><hostdev type="usb"/></devices></domain>'))
            profile.prepare_nested_memory(io.BytesIO(b'<domain><devices/></domain>'))
            sync.assert_not_called()
            write.assert_not_called()
            profile.prepare_nested_memory(io.BytesIO(pci))
            sku.assert_called_with(Path('/sys/class/dmi/id/product_sku'))
            sync.assert_called_once_with()
            self.assertEqual(write.call_args_list, [
                call(Path('/proc/sys/vm/drop_caches'), '1'),
                call(Path('/proc/sys/vm/compact_memory'), '1'),
            ])

    def test_libvirt_hook_runs_only_at_prepare_begin_and_preserves_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            hook = Path(tmp) / 'qemu.d' / 'memory'
            script = Path(tmp) / 'test profile.py'
            log = Path(tmp) / 'input'
            script.write_text("import sys, pathlib\n"
                              "assert sys.argv[1:] == ['prepare-nested-memory']\n"
                              "pathlib.Path(__file__).with_name('input').write_bytes(sys.stdin.buffer.read())\n")
            with patch.object(profile, 'MEMORY_HOOK', hook), patch.object(profile, '__file__', script), \
                    patch.object(profile, 'require_disposable_outer'):
                profile.install_nested_memory_hook()
            for operation, phase in [('start', 'begin'), ('release', 'end'), ('prepare', 'end'),
                                     ('reconnect', 'begin'), ('prepare', 'begin')]:
                result = subprocess.run([hook, 'arbitrary-domain', operation, phase, '-'],
                                        input=b'<domain/>', capture_output=True, check=True)
                self.assertEqual(result.stdout, b'')
                if (operation, phase) == ('prepare', 'begin'):
                    self.assertEqual(log.read_bytes(), b'<domain/>')
                else:
                    self.assertFalse(log.exists())

    def test_cpu_limits_include_parent_limits_even_if_leaf_is_unlimited(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'job/qemu').mkdir(parents=True)
            (root / 'job/cpu.max').write_text('50000 100000\n')
            (root / 'job/qemu/cpu.max').write_text('max 100000\n')
            membership = root / 'membership'
            membership.write_text('0::/job/qemu\n')
            self.assertEqual(profile.cpu_limits(membership, root),
                             ['max 100000', '50000 100000'])

    def test_runner_identity_selects_only_native_cpu_fields(self):
        for vendor, model in [('AuthenticAMD', 'AMD EPYC 9454P 48-Core Processor'),
                              ('GenuineIntel', 'Intel(R) Xeon(R) 6973P-C')]:
            with self.subTest(vendor=vendor):
                result = subprocess.CompletedProcess([], 0, json.dumps({'lscpu': [
                    {'field': 'Vendor ID:', 'data': vendor},
                    {'field': 'Model name:', 'data': model},
                    {'field': 'Unrelated:', 'data': 'synthetic-private-value'},
                ]}).encode())
                with patch.object(profile.subprocess, 'run', return_value=result):
                    self.assertEqual(profile.cpu_identity(), {'vendor': vendor, 'model_name': model})

    def test_runner_identity_can_be_unavailable_without_dumping_native_output(self):
        missing = {'vendor': None, 'model_name': None}
        with patch.object(profile.subprocess, 'run', side_effect=subprocess.TimeoutExpired('lscpu', 3)):
            self.assertEqual(profile.cpu_identity(), missing)
        result = subprocess.CompletedProcess([], 0, b'{"lscpu":[{"field":"Model name:","data":"bad\\nrow"}]}')
        with patch.object(profile.subprocess, 'run', return_value=result):
            self.assertEqual(profile.cpu_identity(), missing)

    def test_libvirt_requires_active_kvm_and_the_requested_vcpu_count(self):
        def response(value):
            return subprocess.CompletedProcess([], 0, json.dumps({'return': value}))

        with patch.object(profile.subprocess, 'run', return_value=response({'enabled': 'tcg'})):
            with self.assertRaisesRegex(RuntimeError, 'expected KVM'):
                profile.require_domain('guest', 1)
        results = [response({'enabled': 'kvm'}), response([{}, {}])]
        with patch.object(profile.subprocess, 'run', side_effect=results):
            with self.assertRaisesRegex(RuntimeError, '2 vCPUs, expected 1'):
                profile.require_domain('guest', 1)
        with patch.object(profile.subprocess, 'run', side_effect=results):
            profile.require_domain('guest', 2)
