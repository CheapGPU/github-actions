# CheapGPU GitHub Actions

Reusable GitHub Actions for CI workflows.

## Capture VM console

Register the capture before launching QEMU or libvirt. Point the live serial output at a file ending in `.log` under `VM_CONSOLE_DIR`. Each invocation gets its own directory outside the guest. The same path is available as the action's `directory` output.

On job failure, the action can print the final 32 KiB of each log through a caller-supplied redactor. The redactor must support `--text -` and return only approved text. A caller can use its own structured diagnostics and omit the redactor. Guest files stay on the runner and the VM controller owns its deadline and exit status.

The action exports `VM_BOOT_FAILURE_DETECTOR` with the path to the bundled Python detector. VM controllers can run it against a fresh serial log for each boot. The detector recognizes a failed `local-fs.target` followed by a reached `emergency.target` in the Ubuntu systemd console. Exit status 0 reports a fixed failure reason, 1 means the log has no conclusive failure, and 2 reports a read or usage error. Python callers can use `detect_boot_failure(path)` directly. The detector reads local evidence and emits no guest log text.

## Set up diagnostic redaction

This action installs checksum-pinned Vector on Linux x86-64 and ARM64, validates the policy, and sets `CHEAPGPU_DIAGNOSTIC_VECTOR` for subsequent steps. Use the `script` output as the `redactor` input to `capture-vm-console` or call it with `--text -` to redact a text stream. The redactor reads registered tokens and other sensitive values from the calling process's environment and emits only redacted diagnostics.
