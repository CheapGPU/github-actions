# CheapGPU GitHub Actions

Reusable GitHub Actions for CI workflows.

From the repository root, use the Node.js version in `.nvmrc` and run
`npm ci`, `npm run format:check` and `npm run lint`. The VM console scripts
and tests use CommonJS.

## Set up native QEMU or libvirt

`actions/setup-libvirt` installs QEMU on disposable Ubuntu x86-64 runners and
selects the Azure Ubuntu archive while preserving the suites and signing policy.
Set `mode: qemu` for a direct QEMU controller. The default `libvirt` mode also
starts and verifies the system libvirt socket. Use `packages` for additional
runner packages. The calling workflow owns KVM device permissions and runner
selection. `actions/setup-ubuntu-mirror` selects the same archive for jobs that
only need to change the APT mirror.

For a workflow that can reschedule a case, set `apt-download-seconds` to a
positive integer. This bounds the combined APT refresh and package fetch on
the runner. Installation runs separately with downloads disabled. The action
returns `ready` after setup. On deadline expiry it returns `runner-apt-timeout`
without installing software. The caller must then skip the workload and return
that result to the scheduler. APT errors and installation failures fail the
step. Leave the input empty for callers without a scheduler.

`actions/setup-playwright-deps` uses the same download budget. Set
`directory` to the workspace after `npm ci` and pass `apt-download-seconds`.
The runner user runs the locked Chromium dependency dry run against fresh
indexes. Only validated package names go to APT. Use `mode: libvirt` for
a combined VM and browser job so the two share one refresh and download.
Install the browser binary separately after a `ready` result.

Before installing packages, `setup-libvirt` emits one `VM_RUNNER` record with
the runner-visible CPU vendor and model, kernel, CPU affinity and cgroup limits,
and the current job user's KVM device access. Both setup modes report it. A
CPU identity that cannot be read appears as `null`. A runner's CPU record
describes that execution layer, while guest diagnostics describe their own layer.

## Install Rust coverage tools

Use the [public Rust coverage setup action](https://github.com/tonypottera24/github-actions/tree/24e5ac8bb901aae6aa7cd604e9e6ee582d8afd28/actions/setup-rust-coverage)
to install `llvm-tools-preview` and the verified `cargo-llvm-cov` binary for
the caller's workspace.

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

### Guest network readiness

Keep the guest's network wait unchanged for ordinary networking. For a
restricted VM with a local IPv4 network and no DNS, pass the profile module's
`IPV4_WAIT_CREDENTIAL` as one SMBIOS type 11 OEM string. This waits for a
routable IPv4 address before network-dependent services start. A default
route is unnecessary. Only use `NO_NIC_WAIT_CREDENTIAL` for a guest without
a network interface.

Use `-smbios type=11,value=<credential>` with QEMU or one `sysinfo/oemStrings/entry`
with libvirt and SMBIOS mode `sysinfo`. Both values use a
[systemd unit drop-in](https://www.freedesktop.org/software/systemd/man/259/systemd-debug-generator.html#systemd.unit-dropin.*)
for that VM. They require systemd 256 or newer and leave the guest's network
configuration and the hypervisor's forwarding policy unchanged.

### Disposable VM test runtime

The action's `runtime` output is a standalone Python module. Load it from the
same pinned checkout as `script`. Use `overlay` to create a fresh qcow2 disk
and `seed_iso` to write a NoCloud seed. The seed installs the scheduled APT
timer mask automatically. Include an inner seed as a payload when nesting.

* Use `serial_test` for one-shot workloads. It checks both timers before
  execution, reports the exit code to the serial port and signals poweroff.
  For a persistent service, use `checked` around the per-boot proof.
* Use `qemu_command` with the selected CPU profile and the workload's devices.
  Use `managed_process` for serial tests or `agent_vm` for QGA tests. The
  latter synchronizes once, checks cloud-init and verifies the timers before
  yielding the guest. Shut it down with `shutdown_qemu` from the console action.
* For a byte-verified rental seed, use `immutable_seed=True` on the disposable
  test disk. The agent stops the timers before masking them. Image builders
  must use `builder=True` and keep the distribution's scheduled updates intact.
* For libvirt domains use `start_domain`, `wait_for` and `remove_domain`.
  The caller supplies the domain XML, readiness observation and deadlines.
  Record the first failure before removing test disks.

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

## Retry slow runner downloads or nested VM boot

Call [nested-vm.yml](.github/workflows/nested-vm.yml) once per case. Supply
the runner label, per-job timeout, checkpoint, scenario and original build
references. Limit the calling job to the permissions required by the test.
Each job checks out the same commit and runs its
`.github/actions/run-vm-acceptance` action with `scenario`, `build` and
`checkpoint-seconds`. The default revision is the caller's commit. Use
`virtual-gpu` with an explicit revision for external Virtual GPU tests.

| Checkpoint | Eligible timeout | Action result |
| --- | --- | --- |
| `runner-apt` | Runner APT download budget expires | `runner-apt-timeout` |
| `first-pci` | First PCI wait exceeds the supplied 60 seconds | `first-pci-timeout` |
| `first-boot` | First inner guest misses the test's own boot readiness deadline | `first-boot-timeout` |

A `first-pci` case may also return `runner-apt-timeout` during setup. Both
timeouts count toward the same three attempts. Guest package downloads and
test failures never qualify for a runner download retry.

The action must confirm cleanup and preserve diagnostics before reporting
a timeout. Keep the original overall deadline. Return `passed` only after
all checks succeed. Fail other errors, including later boot failures,
shutdown errors and unconfirmed writes.

The workflow schedules up to two fresh jobs for the same case. Each keeps
its own log. A third timeout, missing result or mismatched checkpoint fails
the workflow. Only a passing attempt runs **Confirm nested VM acceptance**.
Keep publication outside the retried job.

## Capture VM console

Register the capture before launching QEMU or libvirt. Point the live serial output at a file ending in `.log` under `VM_CONSOLE_DIR`. Each invocation gets its own directory outside the guest. The same path is available as the action's `directory` output.

At the first failure, the VM controller can write the original error and its stage, VM role, and native status to `VM_FIRST_FAILURE_LOG`. Write a single diagnostic record before cleanup and keep the first record if cleanup also fails. The path is in the same private runner directory as the console files.

The action prints the first failure record and the complete lines in the final 32 KiB of each console log when a job fails or the shared nested workflow hands a timed-out attempt to the next runner. The caller-supplied redactor must support `--text -` and return only approved text. A caller can use its own structured diagnostics and omit the redactor. Guest files stay on the runner and the VM controller owns its deadline and exit status.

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

## Check shared CI tool versions

Use `actions/check-tool-versions` after checking out a consumer. Pin that
action and all other actions and reusable workflows from this repository to
the current full commit of `main`. Each check reads the [GitHub Git reference](https://docs.github.com/en/rest/git/refs#get-a-reference)
once and rejects a stale checker even when all pins agree. A failed lookup stops
validation. The check reads tracked workflows and composite actions.
It also compares every tracked `vm-tools.json` with the CPU, shutdown and
boot detector files included in the checked-out action. It does not execute consumer code.
Generating a lock with `--print-vm-lock` works offline.

To update, check out the reviewed main commit in the tools repository. From
the consumer, run the following with `tools` set to that checkout and
`lock` set to the existing VM lock file. Use the printed commit for all
workflow references as well as the check itself.

```bash
revision=$(git -C "$tools" rev-parse HEAD)
echo "$revision"
python3 -I "$tools/actions/check-tool-versions/check.py" --revision "$revision" --print-vm-lock > "$lock"
python3 -I "$tools/actions/check-tool-versions/check.py" --revision "$revision"
```

For offline copies, track `.github/ci-tool-copies.json` mapping each local
path to its source relative to `actions/`, for example
`{"scripts/scope.py":"ci-scope/scope.py"}`. To check another source,
pass `additional-main` as `owner/repository@commit` with the full SHA resolved
by a trusted workflow at run time. This checks every action and reusable
workflow from that repository. No additional repository is queried.
