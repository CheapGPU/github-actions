# CheapGPU GitHub Actions

Reusable GitHub Actions for CI workflows.

## Set up native QEMU or libvirt

`actions/setup-libvirt` installs QEMU on disposable Ubuntu x86-64 runners and
selects the Azure Ubuntu archive while preserving the suites and signing policy.
Set `mode: qemu` for a direct QEMU controller. The default `libvirt` mode also
starts and verifies the system libvirt socket. Use `packages` for additional
runner packages. The calling workflow owns KVM device permissions and runner
selection. `actions/setup-ubuntu-mirror` selects the same archive for jobs that
only need to change the APT mirror.

## Install Rust coverage tools

`actions/setup-rust-coverage` installs `llvm-tools-preview` for the active
rustup toolchain in the caller's workspace. It verifies the `cargo-llvm-cov`
archive before installation and adds the tool to `PATH`. The caller controls
the test command, coverage targets, and report policy.

## Select CI work by changed path

`actions/ci-scope` reads a caller-owned version 1 JSON policy and returns the
selected jobs as booleans in the `selection` output. Check out the exact
candidate with its history (`fetch-depth: 0`). Pull requests compare the
tested merge against its event base. Merge groups compare the whole candidate
against the queue event base. Empty or unavailable diffs select all work.

Provide `main_branch`, the `jobs` list and ordered `rules` containing `patterns`,
`jobs` and a `reason`. Use an empty `jobs` list on a rule to skip work for that
path, and use empty `always_run_on_main_push` and `gated_jobs` lists when the
caller has no such policy. An unclassified path selects all jobs. The calling
workflow owns its required checks and release decisions.

## VM CPU profiles

Use `actions/vm-cpu-profiles` to get the `script` output. The Python module
exports `select_profile(name)` and the QEMU and libvirt KVM CPU settings.

| Profile | Default vCPUs |
| --- | --- |
| `direct` | 2 in one VM |
| `nested` | 2 outer, 1 inner |

Pass an explicit `vcpus` argument to `select_profile` when a caller needs a
different direct or outer VM size. Pass `virtual_gpu=True` when the VM uses
Virtual GPU devices. This selects `host,fsrm=off,fsrs=off` so Linux can fill
GPU page tables with fewer trapped BAR writes. For nested guests, apply this
setting on the outer QEMU process and keep libvirt host passthrough inside.

Use `cpu` to report the selected topology,
requested vCPUs, process affinity and cgroup v2 limits.
Use `domain` on a live or paused libvirt domain to verify the active accelerator
and vCPU count through QMP. This check requires QEMU 10.2 or newer.
Each caller chooses its runner and creates its own fixtures.

### Preparing memory for a nested VM

Set the SMBIOS type 1 SKU to the module's `NESTED_VM_SKU` only on a disposable
outer CI VM. Inside that VM, call `install_nested_memory_hook()` or run
`python3 vm_cpu_profiles.py install-nested-memory-hook` once as root before
installing libvirt. The daemon discovers the hook at its first startup.
Keep the verified script at its root-owned path throughout the test.

At each libvirt `prepare/begin`, the hook checks for a PCI host device in
the domain XML. For those domains it verifies the marker, syncs writes,
frees clean file cache and compacts memory before VFIO pins guest RAM.
It leaves the kernel's huge page policy and the domain XML unchanged.

These operations affect every process in the outer VM. Never mark a runner,
shared host or customer VM for this operation.

## Retry a slow first VFIO cycle

Call [vfio-acceptance.yml](.github/workflows/vfio-acceptance.yml) once per
nested test case. Pass a GitHub-hosted `runner` label, the per-job
`timeout-minutes`, and two strings, `scenario` and `build`. The workflow
checks out the caller's revision on each runner with read-only permissions.
The caller supplies `.github/actions/run-vm-acceptance` in that checkout.

The action receives the same `scenario` and `build` on each attempt. It also
receives `first-pci-seconds` (60). Start this clock at the first GPU PCI
domain wait. Keep the existing overall deadline. After the VM releases the
device, return the action output `result=first-pci-timeout` only when this
shorter deadline expired. Preserve the diagnostics in the job log and
summary. Return `result=passed` only after the entire case has passed and
its evidence is available. Fail the action for all other errors.

A first-cycle timeout schedules a new job for the same case, up to two
retries. Each job keeps its own log. A third timeout, a missing result or
an unrecognized result fails the workflow. The workflow never requests a
CPU vendor or reruns a publishing job.

## Capture VM console

Register the capture before launching QEMU or libvirt. Point the live serial output at a file ending in `.log` under `VM_CONSOLE_DIR`. Each invocation gets its own directory outside the guest. The same path is available as the action's `directory` output.

On job failure, the action can print the final 32 KiB of each log through a caller-supplied redactor. The redactor must support `--text -` and return only approved text. A caller can use its own structured diagnostics and omit the redactor. Guest files stay on the runner and the VM controller owns its deadline and exit status.

The action exports `VM_BOOT_FAILURE_DETECTOR` with the path to the bundled Python detector. VM controllers can run it against a fresh serial log for each boot. The detector recognizes a failed `local-fs.target` followed by `emergency.target`, or a systemd manager startup failure followed by PID 1 freezing execution. Exit status 0 reports a fixed failure reason, 1 means the log has no conclusive failure, and 2 reports a read or usage error. Python callers can use `detect_boot_failure(path)` directly. The detector reads local evidence and emits no guest log text.

The same directory contains `qemu_shutdown.py`. Controllers can use
`VmPhases(now, overall_deadline, boot_seconds=...)` with monotonic timestamps.
Call `advance(phase, now)` on observed boundaries and enforce `deadline` on
each wait. Inspect `phase` and `durations(now)` on success or failure.
The initial boot has a caller-selected readiness budget. For a warm restart,
pass `reboot=True` and advance to `boot` at the outgoing kernel's restart
signal. The outgoing guest has 90 seconds to reach that boundary.
The `test` phase uses the remaining overall budget. Advance to `finalize` at
script completion and `shutdown` at the poweroff request. Each of these last
two phases has a 90-second limit, capped by the original overall deadline.
Duplicate and late signals cannot extend a wait. The caller validates the
guest result and process exit separately.

QEMU test controllers that already have a connected Guest Agent can use
`shutdown_qemu(agent, process)` from `qemu_shutdown.py`. It sends powerdown
over the existing connection and waits up to 90 seconds for a clean QEMU exit
after the agent disconnects. The surrounding controller owns cleanup and its
overall test deadline.

## Set up diagnostic redaction

This action installs checksum-pinned Vector on Linux x86-64 and ARM64, validates the policy, and sets `CHEAPGPU_DIAGNOSTIC_VECTOR` for subsequent steps. Use the `script` output as the `redactor` input to `capture-vm-console` or call it with `--text -` to redact a text stream. The redactor reads registered tokens and other sensitive values from the calling process's environment and emits only redacted diagnostics.
