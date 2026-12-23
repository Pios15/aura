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

Three repetitions on Linux with Python 3.12.3 using the parallel wave
implementation gave the following counts. Timing includes planning, approval, orchestration
and subprocess startup. The machine was not dedicated to benchmarking.

| Strategy | Operator calls | Reviewer sessions | Verifier calls | Assignment bytes | Median wall time |
|---|---:|---:|---:|---:|---:|
| One coherent assignment | 1 | 1 | 2 | 189 | 0.889 s |
| Three serial assignments | 3 | 3 | 6 | 633 | 2.136 s |
| Guided parallel with shared review | 3 | 2 | 6 | 633 | 2.042 s |
| Unattended parallel with shared review | 3 | 2 | 6 | 633 | 1.702 s |

The single, serial and auto-shared cases use unattended execution. The
shared case uses guided engine commands with scripted approvals. Each candidate gets
a verification run and each combined commit gets another. Shared review
saves one session here. Assignment bytes measure the rendered assignment
files, excluding repository reads, model prompts and review logs.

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
