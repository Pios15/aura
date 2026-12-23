# Offline orchestration comparison

From an AURA checkout with Linux, Python 3.9+, Git and standard shell tools,
run the following command. No project, Docker daemon or model account is
needed. The harness runs only its own fixed fixture scripts locally.

```sh
python3 -B benchmarks/offline.py --repeat 3
```

All strategies must produce identical Git trees containing a synthetic
vocabulary, selection and editor file. A real Git repository, workflow
journal, candidate patch and combined checks are used. Docker, the Operator
and Reviewer are test doubles. The Reviewer supplies a deterministic
favorable verdict to exercise the protocol. There are no live PRs.

## Example run

Three repetitions on Linux with Python 3.12.3 gave the following counts.
Timing includes planning, approval, orchestration and subprocess startup.
The machine was shared. Commands count workflow invocations after preparing
the input, excluding setup, writing a plan and observing progress.

| Strategy | Commands | Operator calls | Reviewer sessions | Verifier calls | Assignment bytes | Median wall time |
|---|---:|---:|---:|---:|---:|---:|
| One objective via `do` | 1 | 1 | 1 | 2 | 355 | 0.755 s |
| One planned assignment | 3 | 1 | 1 | 2 | 189 | 0.908 s |
| Three serial assignments | 5 | 3 | 3 | 6 | 633 | 2.213 s |
| Guided parallel with shared review | 11 | 3 | 2 | 6 | 633 | 2.137 s |
| Unattended parallel with shared review | 5 | 3 | 2 | 6 | 633 | 1.872 s |
| Local batch via `auto --plan` | 1 | 3 | 2 | 6 | 763 | 1.615 s |

The guided case scripts separate approvals, dispatch, review and acceptance.
All other cases use unattended execution. Each candidate gets a verification
run and each combined commit gets another. Shared review saves one Reviewer
session here. The local batch removes four engine commands from the unattended
parallel case while retaining its checks. Assignment bytes measure the
rendered assignment files, excluding repository reads, model prompts and
review logs. The new local modes include exact permitted paths in those files.

This measures fixed coordination work. It cannot predict account allowance,
GPU cost, success probability or whether one agent can solve a real feature
as well as several. Use decomposition when isolation, parallelism or review
boundaries justify those extra checks. Avoid splitting files merely to fill
an Operator slot.

## Live evaluation protocol

With explicit project and account authorization, start each strategy from
the same committed tree in separate state directories. Use equivalent
acceptance criteria, model versions, reasoning effort, verification policy,
time limits and spending constraints. Include a direct agent baseline.
Record total attempts, failed runs, missing telemetry, time spent by humans,
wall time, accepted criteria, escaped defects and seeded defect detection.
Track cached input separately without adding it to total input again.
Keep logs private and publish aggregate results including denominators.
