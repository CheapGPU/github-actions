# CheapGPU GitHub Actions

Reusable GitHub Actions for CI workflows.

## VM CPU profiles

Use `actions/vm-cpu-profiles` to get the `script` output. The Python module
exports `select_profile(name)` and the QEMU and libvirt KVM CPU settings.

| Profile | Default vCPUs |
| --- | --- |
| `direct` | 2 in one VM |
| `nested` | 2 outer, 1 inner |

Pass an explicit `vcpus` argument to `select_profile` when a caller needs a
different direct or outer VM size. Use `cpu` to report the selected topology,
requested vCPUs, process affinity and cgroup v2 limits.
Use `domain` on a live or paused libvirt domain to verify the active accelerator
and vCPU count through QMP. This check requires QEMU 10.2 or newer.
Each caller chooses its runner and creates its own fixtures.

## Capture VM console

Register the capture before launching QEMU or libvirt. Point the live serial output at a file ending in `.log` under `VM_CONSOLE_DIR`. Each invocation gets its own directory outside the guest. The same path is available as the action's `directory` output.

On job failure, the action can print the final 32 KiB of each log through a caller-supplied redactor. The redactor must support `--text -` and return only approved text. A caller can use its own structured diagnostics and omit the redactor. Guest files stay on the runner and the VM controller owns its deadline and exit status.

The action exports `VM_BOOT_FAILURE_DETECTOR` with the path to the bundled Python detector. VM controllers can run it against a fresh serial log for each boot. The detector recognizes a failed `local-fs.target` followed by a reached `emergency.target` in the Ubuntu systemd console. Exit status 0 reports a fixed failure reason, 1 means the log has no conclusive failure, and 2 reports a read or usage error. Python callers can use `detect_boot_failure(path)` directly. The detector reads local evidence and emits no guest log text.

QEMU test controllers that already have a connected Guest Agent can use
`shutdown_qemu(agent, process)` from `qemu_shutdown.py`. It sends powerdown
over the existing connection and waits up to 90 seconds for a clean QEMU exit
after the agent disconnects. The surrounding controller owns cleanup and its
overall test deadline.

## Set up diagnostic redaction

This action installs checksum-pinned Vector on Linux x86-64 and ARM64, validates the policy, and sets `CHEAPGPU_DIAGNOSTIC_VECTOR` for subsequent steps. Use the `script` output as the `redactor` input to `capture-vm-console` or call it with `--text -` to redact a text stream. The redactor reads registered tokens and other sensitive values from the calling process's environment and emits only redacted diagnostics.
