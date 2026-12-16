# CheapGPU GitHub Actions

Reusable GitHub Actions for CI workflows.

## Capture VM console

Register the capture before launching QEMU or libvirt. Point the live serial output at a file ending in `.log` under `VM_CONSOLE_DIR`. Each invocation gets its own directory outside the guest. The same path is available as the action's `directory` output.

On job failure, the action can print the final 32 KiB of each log through a caller-supplied redactor. The redactor must support `--text -` and return only approved text. A caller can use its own structured diagnostics and omit the redactor. Guest files stay on the runner and the VM controller owns its deadline and exit status.

## Set up diagnostic redaction

This action installs checksum-pinned Vector on Linux x86-64 and ARM64, validates the policy, and sets `CHEAPGPU_DIAGNOSTIC_VECTOR` for subsequent steps. Use the `script` output as the `redactor` input to `capture-vm-console` or call it with `--text -` to redact a text stream. The redactor reads registered tokens and other sensitive values from the calling process's environment and emits only redacted diagnostics.
