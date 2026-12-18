import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    'nested_kvm', Path(__file__).parents[1] / 'actions/nested-kvm/nested_kvm.py')
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


class NestedKvmTests(unittest.TestCase):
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
