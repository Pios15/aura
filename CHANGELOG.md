# AURA 0.8.2 (unreleased)

- Preserve metered totals when cached input is missing or invalid.
  Consumers of JSON usage summaries should handle a null cache count.
- Check nested shell write restrictions and network namespace separation
  before each Operator wave, including retries.
- Opt into a [filtered nested Operator sandbox](docs/sandbox.md) at planning
  time on Linux x86-64. The default and verifier isolation stay unchanged.
  Adapter readiness checks now require a pinned epic.
- [Submit a background job](docs/autonomy.md#keep-working-after-closing-a-terminal)
  with a private log and the usual approval checks. No automatic restarts.
- Observe and cancel a confirmed provider wait from another terminal.
- Create private project state directories even under a shared umask.
- [Check shell sandbox startup](docs/guide.md#check-local-readiness) offline
  with `aura doctor --full` before spending an Operator attempt.
- [Identify empty scoped patches](docs/autonomy.md#diagnose-an-empty-patch)
  separately from unauthorized edits, including in historical status output.
- Describe the execution environment to Operators and give Reviewers a
  [bounded evidence index](docs/autonomy.md#review-and-recovery). Actual
  token savings and review quality need matched live trials.

Update the launcher and all locked helpers, including `operator_sandbox.py`. Existing workflow state and approval hashes are supported.

# AURA 0.8.1

- Choose a [session profile](docs/autonomy.md#execution-profiles) and preview
  a new objective or batch before launching workers.
- [Correct one reviewed candidate](docs/autonomy.md#correct-a-reviewed-candidate)
  on the original task. Detect insufficient attempt capacity up front.
- Clarify [which security findings require an owner decision](docs/autonomy.md#interpret-a-review-stop).
  Status now shows exhausted task attempts alongside the review verdict.
- [Wait for a provider limit](docs/autonomy.md#wait-for-a-provider-limit)
  with one explicit confirmation and fresh checks after the delay.

Upgrade the helpers together, including `profiles.py`. Existing hours and
token options remain available. No workflow state migration is required.

# AURA 0.8.0

- Diagnose authentication failures by role and [renew one login](docs/guide.md#renew-a-login).
- [Retry or resume a single task](docs/autonomy.md#retry-or-resume-one-task)
  with a preview and a one-use confirmation. Missing consumption stays unknown.
  A narrowly scoped exception for one failed Operator requires explicit consent.
- Inspect cumulative reported usage and preview an existing autonomous plan
  with `aura auto EPIC --hours HOURS --preview`.
- [Plan one GitHub issue](docs/guide.md#run-one-github-issue) without a parent issue.

Policy API 1 and existing approval hashes remain supported. Custom adapters
must opt into direct issue intake and unmetered retry separately. Upgrade all
helpers together, including `continuation.py`. Keep active workflows on their
reviewed lock until their runners finish.

# AURA 0.7.1

- Recover a scoped candidate after losing the host process during verification.
  Run `aura recover EPIC`, inspect status and request one fresh
  [verifier-only check](docs/guide.md#recover-an-interrupted-verification)
  with `aura reverify EPIC TASK`. Original evidence stays intact. Independent
  review and combined verification remain mandatory.
- Persist Operator usage before verification. Read usage from the original
  worker log for interrupted 0.7.0 verification checkpoints that lack it.

## Upgrade from 0.7.0

Wait for active runners to finish. Preserve private state and the existing
lock. After the release is published, use the trusted launcher from the
reviewed tag, run `aura update 0.7.1` and `aura verify`, and review the
lock change. Keep the same policy and assignment inputs. Policy API 1,
approval hashes and workflow schema 1 are unchanged. A 0.7.0 runner
cannot interpret the new interrupted-verification recheck, so finish the
workflow with the upgraded helpers.

# AURA 0.7.0

AURA now requires a recorded independent review before integration.
The guided workflow remains available. Bounded unattended execution is
experimental.

## Fixes for existing projects

- Acceptance checks the exact assignment, candidate patch, verification
  evidence and favorable review. Resuming dependent work checks the
  existing integration history.
- Verifier exits 75 and 125 no longer trigger another Operator. Automatic
  retries require a confirmed failure before the Operator could start.
  Use `aura reverify EPIC TASK` for one explicit recheck of a failed
  candidate after investigating the original failure.
- Interrupted reservations, integration and uncertain PR creation have
  recovery paths. Publication checks the target and refuses to overwrite
  an existing branch.

## New capabilities

- Run one objective with `aura do` or a reviewed batch with `aura auto`.
  Specify exact files and a duration. Corrections and draft publication
  require separate authorization. AURA never merges consumer PRs.
- Inspect progress with `aura list`, `aura status` and `aura watch`.
  Use `aura cancel`, `aura recover` and `aura evidence` for interruption
  handling and local verification receipts.
- Opt into network-disabled verifier containers. Session token thresholds
  include Operators and Reviewers and apply between calls. A running wave
  can exceed the threshold. Provider usage cannot establish remaining quota.

## Upgrade from 0.5 or 0.6

1. Finish active work, back up private state and update the trusted AURA
   launcher checkout to the reviewed `v0.7.0` tag. Keep the prior lock.
2. In the consumer checkout run `aura update 0.7.0`, then `aura verify`
   and `aura doctor --full`. Review the lock before committing it.
   Existing projects using copied helpers should upgrade all helpers together.
3. Review any previously integrated assignment missing an independent
   verdict with `aura review EPIC TASK`. An unversioned approved task
   with earlier attempts can represent an interrupted retry. Inspect it
   and explicitly approve it again before dispatch.
4. Policy API 1 remains supported. Existing adapters stay guided unless
   they explicitly adopt the unattended execution contract. Rollback
   restores helper selection only. Avoid downgrading an active workflow.

Read the [setup guide](docs/guide.md) and [unattended execution guide](docs/autonomy.md)
before granting access. Offline fixtures exercise the workflow and container
boundaries. Live provider and automated draft PR trials remain open for 0.8.0.
