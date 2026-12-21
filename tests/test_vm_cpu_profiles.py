import importlib.util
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
        with patch.object(profile.os, 'sync') as sync, \
                patch.object(Path, 'write_text', autospec=True) as write, \
                patch.object(Path, 'read_text', autospec=True) as sku:
            sku.return_value = 'ordinary VM'
            with self.assertRaisesRegex(RuntimeError, 'disposable outer VM'):
                profile.prepare_nested_memory()
            sync.assert_not_called()
            write.assert_not_called()

            sku.return_value = profile.NESTED_VM_SKU + '\n'
            profile.prepare_nested_memory()
            sku.assert_called_with(Path('/sys/class/dmi/id/product_sku'))
            sync.assert_called_once_with()
            self.assertEqual(write.call_args_list, [
                call(Path('/proc/sys/vm/drop_caches'), '1'),
                call(Path('/proc/sys/vm/compact_memory'), '1'),
            ])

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
