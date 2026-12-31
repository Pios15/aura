# Nested Operator sandbox

**Experimental on native Linux x86-64 with rootless Docker.** The default
uses Docker's seccomp policy. Keep it when the standard worker passes its
readiness check. AURA never switches profiles in response to a failure.

The owner can explicitly select `nested-v1` for one new plan. This gives
Bubblewrap permission to create a sandbox inside the Operator container.
It also exposes additional kernel operations to **every process in that
container**. The rule comparison and regression tests below are reproducible.
An independent Codex review of RC5 (`7f41f86`) supported experimental
opt-in use. A live consumer trial passed on that revision. This was a
code review and compatibility test, with no external security certification.

## Check the intended worker

Use a trusted local image and a configured login slot. The login check
mounts its volume read-only. The separate shell probe uses an empty temporary
Codex home, no project or login mounts and no network. It checks for active
seccomp filtering, no effective capabilities and no privilege escalation.
It runs a sandboxed no-op and a scratch write with the workspace-write policy.
For `nested-v1`, it also requires a different network namespace inside
the shell and a denied write to a temporary directory outside the workspace
that the outer process can write. The directory exists only during the probe.
The probe cannot establish model access or test an authenticated session.

```sh
aura doctor --full --slot 1
# After reviewing and accepting the additional exposure
aura doctor --full --slot 1 --operator-sandbox nested-v1
```

If the second check passes, preview the actual objective with the same
option. Remove `--preview` only when the paths, limits and settings are approved.

```sh
aura do "Document empty input" --allow docs/parser.md --profile quick \
  --operator-sandbox nested-v1 --preview
```

The option also works with `aura plan` and `aura auto --plan`. An objective,
issue body, project configuration or plan file cannot enable this option.
The name and SHA-256 appear in the preview. The engine includes the filter
digest in the pinned Operator flags, approval hashes, grant, Operator
manifest and completed evidence. Use the same reviewed AURA lock throughout
the plan. An existing plan cannot switch to a different profile.

For an existing plan use `aura doctor --full --epic 42 --slot 1`. This checks
the pinned image and Operator settings. Specify the actual slot or slots
to check. A planned adapter workflow supplies its own settings. For a trusted
adapter, `configure_operator()` may return `workflow.OperatorOptions.nested()`.
The legacy unconfined adapter switch is incompatible with this profile.
AURA refuses to attest an unconfined configuration or guess an adapter's
settings without a plan.

A nested dispatch repeats the offline check before reserving any attempts
for each wave, including a retry after container creation fails.
Failure leaves the workflow available for inspection and
spends no Operator attempt. The standard profile retains explicit preflight.
A failed check never authorizes switching to unconfined mode.

## Security boundary and rule review

[Docker's seccomp documentation](https://docs.docker.com/engine/security/seccomp/)
describes how a custom filter replaces the daemon default. The
[profile generator](../skills/aura/operator_sandbox.py) has a fixed
default-deny allowlist. It requires a read-only container root and isolated
Codex settings. The Operator keeps its writable scratch space, dedicated
login volume and provider connectivity. Shell network access is disabled.
The profile never applies to candidate verification, rechecks or combined
verification. Those containers keep their original seccomp and network
settings. There are no additional host mounts, capabilities or daemon changes.

The comparison uses the [pinned Moby default](https://github.com/moby/profiles/blob/8c7b0d245fcc96dcb12ded02e1c2a976933cda90/seccomp/default.json)
for amd64 with all capabilities dropped. An installed daemon may have
different defaults. The five additional permissions are listed below.
[Bubblewrap's setup code](https://github.com/containers/bubblewrap/blob/main/bubblewrap.c)
and its [bind mount logic](https://github.com/containers/bubblewrap/blob/main/bind-mount.c)
explain the relevant operations.

| Call | Added permission | Purpose |
| --- | --- | --- |
| `clone` | Exact flags `0x78020011` | Create user, mount, IPC, PID and network namespaces together with SIGCHLD |
| `unshare` | Only `CLONE_NEWUSER` | Create the inner user namespace |
| `mount` | Eight exact flag combinations and one masked bind-remount rule requiring NOSUID | Construct the private filesystem and apply restrictions |
| `pivot_root` | Allowed | Switch to the new filesystem root |
| `umount2` | Only `MNT_DETACH` | Detach the old root |

Seccomp checks syscall numbers and argument values. It cannot authenticate
the calling program or inspect mount path strings. The kernel still enforces
namespace permissions. See the [Linux seccomp documentation](https://docs.kernel.org/userspace-api/seccomp_filter.html).
The filter denies `setns`, `ptrace`, `bpf`, `perf_event_open` and the new
mount API. `clone3` returns ENOSYS for libc fallback. Some workloads may
need calls outside this allowlist. Stop and review failures.

## Reproduce the checks

From the AURA checkout, supply a local copy of the exact Moby JSON linked
above. The audit checks its digest, compares syscall permissions and prints
the generated filter digest. No baseline file is needed at runtime.

```sh
python3 -B tests/audit_sandbox.py /path/to/default.json
python3 -B -m unittest discover -s tests -p test_operator_sandbox.py -v
```

The expected profile SHA-256 is
`185a16ad280113be7cde8931b1bde185d6aaa3b1fd8b13759dc82b6242238f72`.
A changed profile needs a new review. AURA refuses to apply mismatched bytes.

On a regression host where Docker defaults deny nested namespaces, run
the following with each supported local worker image.

```sh
python3 -B tests/smoke_workers.py --image LOCAL_IMAGE --sandbox-pair
```

This explicitly tests both filters on the same immutable image without a
provider call. It requires a specific baseline namespace denial and a
successful filtered shell, scratch write, outside write denial and separate
inner network namespace. A generic failure, a CLI
syntax error or unexpected baseline success cannot pass this comparison.
Use `--sandbox-only` for a standalone default readiness check on other hosts.
