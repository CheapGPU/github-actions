"""Validate a consumer against the immutable public action checkout."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


SOURCE = Path(__file__).resolve().parents[2]
REPOSITORY = 'CheapGPU/github-actions'
SHA = re.compile(r'[0-9a-f]{40}')
VM_TOOLS = (
    'vm-cpu-profiles/vm_cpu_profiles.py',
    'capture-vm-console/qemu_shutdown.py',
    'capture-vm-console/systemd_boot_failure.py',
)
# GitHub requires literal uses targets. Include quoted scalars and YAML anchors.
USES = re.compile(r"""(?m)(?:^|[\s{,])['"]?uses['"]?\s*:\s*(?:&[\w-]+\s+)?['"]?([\w.-]+/[\w./-]+)@([^'"\s,}]+)""")


def vm_lock(revision):
    return {'revision': revision, 'sha256': {
        name: hashlib.sha256((SOURCE / 'actions' / name).read_bytes()).hexdigest()
        for name in VM_TOOLS
    }}


def pins_from(text):
    pins = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        name, _, revision = line.strip().rpartition('@')
        if not name or not SHA.fullmatch(revision) or name.lower() in pins:
            raise ValueError('Expected one action@commit per line')
        pins[name.lower()] = revision
    return pins


def check(root, revision, additional):
    """Read data only. Never import or run anything in the candidate."""
    if not SHA.fullmatch(revision):
        raise ValueError('Pin the checker to a full commit SHA')
    pins = pins_from(additional)
    paths = subprocess.check_output(['git', 'ls-files', '-z'], cwd=root)
    tracked = set(paths.decode().split('\0')) - {''}
    errors = []
    for name in sorted(tracked):
        path = Path(name)
        workflow = name.startswith('.github/workflows/') and path.suffix in ('.yml', '.yaml')
        if not (workflow or path.name in ('action.yml', 'action.yaml', 'vm-tools.json')):
            continue
        target = root / name
        if target.is_symlink():
            errors.append(f'{name}: expected a regular file')
            continue
        if path.name == 'vm-tools.json':
            if json.loads(target.read_text()) != vm_lock(revision):
                errors.append(f'{name}: regenerate with check.py --print-vm-lock at {revision}')
            continue
        text = '\n'.join(line for line in target.read_text().splitlines()
                         if not line.lstrip().startswith('#'))
        for match in USES.finditer(text):
            action, actual = match.groups()
            key = action.lower()
            expected = revision if key.startswith(REPOSITORY.lower() + '/') else pins.get(key)
            if expected and actual != expected:
                errors.append(f'{name}: pin {action} to {expected}')

    manifest = '.github/ci-tool-copies.json'
    if manifest in tracked:
        if (root / manifest).is_symlink():
            raise ValueError('Expected a regular copy manifest')
        copies = json.loads((root / manifest).read_text())
        if not isinstance(copies, dict) or not copies:
            raise ValueError('Expected a nonempty mapping of vendored files')
        for local, original in copies.items():
            source = SOURCE / 'actions' / original
            if (local not in tracked or (root / local).is_symlink() or
                    not source.resolve().is_relative_to(SOURCE / 'actions') or
                    not source.is_file() or (root / local).read_bytes() != source.read_bytes()):
                errors.append(f'{local}: expected a copy of actions/{original} at {revision}')
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--additional-pins', default='')
    parser.add_argument('--print-vm-lock', action='store_true')
    args = parser.parse_args()
    if not SHA.fullmatch(args.revision):
        parser.error('A full commit SHA is required')
    if args.print_vm_lock:
        print(json.dumps(vm_lock(args.revision), indent=2))
        return
    errors = check(Path.cwd(), args.revision, args.additional_pins)
    if errors:
        raise SystemExit('\n'.join(errors))
    print('Checked shared CI tools at', args.revision)


if __name__ == '__main__':
    main()
