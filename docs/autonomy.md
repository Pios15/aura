# Unattended execution

Experimental. Use a trusted project and a working Operator login volume.
The default policy supports new local objectives and batches. Project
adapters remain guided unless they [opt into existing-epic execution](guide.md#adapter-autonomy-api-1).
Do not bypass a project's adapter to enable unattended mode. Before
starting, run [the full local readiness check](guide.md#check-local-readiness)
for the Operator slots you intend to use.

## One objective

```sh
aura do "Handle empty parser input and add a regression test" \
  --epic 42 --profile standard --allow src/parser.py --allow tests/test_parser.py \
  --correct-once --draft
```

This invocation authorizes one new assignment from the configured local
target branch, private integration and the specified optional actions.
Omit `--epic` to allocate a local ID automatically. `aura list` shows
the project's unarchived epics, including automatically allocated IDs.
Neither command creates a GitHub issue. AURA refuses to overwrite a plan.

Use `--simple` for the project's economical profile and `--slot 2` to use
the second login. `--tokens N` can tighten the Operator threshold for
a new objective. It cannot stop a turn already in progress. Supply an
optional single-line `--title` for the public commit and PR. Otherwise
the public title describes the local ID without repeating your prompt.

## Execution profiles

Use `--profile` in place of `--hours` for a time and task limit.
Each continuation covers one task.

| Profile | Minutes | Maximum tasks |
| --- | ---: | ---: |
| quick | 15 | 1 |
| standard | 45 | 1 |
| extended | 240 | 4 |

Add `--preview` to `do` or `auto` to inspect the scope, models, estimated
maximum role executions, verification settings and permissions without saving
a new plan or launching workers. A single role can make many provider calls.
Run again without `--preview` to authorize the current inputs. Profiles leave
corrections and publication off unless explicitly requested.

Add named profiles to the top level of `.aura/config.json`. Built-in names
are reserved. Choose positive integers and at most 1,440 minutes.

```json
{"profiles": {"pair": {"minutes": 60, "max_tasks": 2, "session_tokens": 900000}}}
```

The optional `session_tokens` sets a ceiling on the requested session
threshold. With a profile and no explicit `--session-tokens`, AURA takes
the lower of the profile ceiling and the most recent positive session
threshold, where present. Without either, there is no session token cap.
Project limits and adapter checks still apply. Minutes cannot predict how
much subscription allowance a task will consume.

## Start a local batch

Use one command when you have reviewed a multi-task plan and want to
authorize its execution without GitHub issue setup. Keep the plan outside
the target checkout if its contents are private. Here is a small example
for a project with an existing parser and verifier.

```json
[
  {
    "id": "parser", "title": "Handle empty parser input",
    "scope": "Return an empty list for empty input and add a regression test.",
    "acceptance": "Nonempty input still produces the same tokens.",
    "verification": "Run the parser suite.",
    "allowed_files": ["src/parser.py", "tests/test_parser.py"]
  },
  {
    "id": "docs", "title": "Document empty parser input",
    "scope": "Explain the empty input behavior with a runnable example.",
    "acceptance": "The example matches the tested parser.",
    "verification": "Run the documentation checks.",
    "allowed_files": ["docs/parser.md"], "depends_on": ["parser"]
  }
]
```

```sh
aura auto --plan ../parser-plan.json --hours 4 \
  --allow src/parser.py --allow tests/test_parser.py --allow docs/parser.md \
  --title "Handle and document empty parser input"
```

The command creates a new local epic and prints its ID. Omit `--plan`
when resuming that ID. Task titles become public commit subjects if you
publish. `--title` sets the PR title. Each `allowed_files` list must be
nonempty and fit inside the explicit CLI file list. The plan cannot
authorize publication, select credentials or change models. Use `--simple`
or `--tokens N` to configure the whole new plan.

For independent tasks, `--jobs N` assigns slots 1 through N in plan order,
cycling back to 1. Check those slots first. A task waits for all its
dependencies regardless of available slots. Use `--shared-review` for
same-base parallel work. Prefer a single objective if the change and its
tests can be reviewed comfortably together.

## An existing plan

```sh
aura auto 43 --hours 4 --allow src/parser.py --allow tests/test_parser.py
```

Approve the tasks first with the guided workflow. The new grant covers the
whole epic, including previously integrated changes if publishing. Each
invocation has its own duration (positive, at most 24 hours), exact allowed
files and optional actions. By default it runs in the foreground until work is done,
blocked or expired. Keep the host awake and the process running. Use
`aura status 43` in another terminal for stages, attempts, verdicts and
blockers. Use Ctrl-C to interrupt. Inspect state and remote effects before
authorizing a new invocation.

For separate file boundaries on a two-task plan, approve each task once.

```sh
aura approve 43 parser --slot 1 --allow src/parser.py
aura approve 43 tests --slot 2 --allow tests/test_parser.py
aura auto 43 --hours 4 --jobs 2 --shared-review
```

Repeat `--allow` for additional files. Each assignment's list is bound to
its approval and applies to guided runs and corrections too. The list
limits the patch, not read access to the snapshot. When every assignment
has a scoped approval, `auto` can derive the session list from their union.
An explicit session list must cover all approved lists and cannot expand
a scoped assignment. Unscoped assignments share the explicit session list.
A pending launch from `do` needs a fresh session after interruption.
A pending automatic correction also requires `--correct-once` and counts
against the new session's correction limit.

- AURA defaults to one assignment at a time. For an approved parallel plan
  add `--jobs 2` to `auto`. This cannot exceed the plan's pinned concurrency.
  Only ready assignments with distinct login volumes can run together.
  Reservation checks cover the whole selected wave. A blocked task prevents
  its dependents and final publication. Other independent tasks can continue.
  Unapproved tasks are never launched.
- Add `--shared-review` with two or more jobs to review same-base candidates
  in one independent session. Each verdict and patch hash is checked separately.
  Corrections get a new review. Integration remains serial in plan order,
  with a combined check for each candidate before releasing dependencies.
  A conflict or failed combined check leaves the previous verified head intact.
  Approved work can run on a newly verified integrated head.
- `--correct-once` authorizes one additional Operator per task per invocation
  only for a verified candidate with a changes-requested review on the
  current base. It reuses the patch and findings, rechecks budgets and
  requires fresh verification and independent review. Without this option,
  AURA parks that work. Failed verification never triggers another Operator.
- `--draft` authorizes a push to the generated feature branch and a draft
  GitHub PR after all assignments pass. It requires the remote target still
  to match the plan. GitHub workflows may be triggered by these writes.
  Omitting this flag keeps integration local. A later `auto` invocation can
  authorize draft publication. A historical URL is a receipt only.
  Local objectives default to generic titles so the raw objective
  stays out of these fields. Always check that permitted files are safe
  to share. For uncertain writes, see [reconciliation](guide.md#durable-epic-workflow).
- Stage timeouts and Operator budgets still apply. The session duration
  limits local orchestration. Cleanup can take longer. A remote action
  already sent can finish after cancellation. Status reports durable Reviewer usage separately.
  Operator thresholds exclude Reviewer sessions. No automatic account or model fallback.

## Keep working after closing a terminal

For an already approved epic, check the permissions first and then submit
the same work in a separate Linux session.

```sh
aura auto 43 --profile standard --preview
aura background auto 43 --profile standard
aura list
aura watch 43
```

The launcher also accepts `background do` and confirmed `retry`, `resume`
and `correct` commands. Keep previews in the foreground. An explicit epic ID
makes a new objective easier to find. Background jobs have no interactive
input. They use the invoking user's environment and the same locked engine,
adapter and approval checks. They cannot answer a quota prompt or authorize
a retry for you. For an eligible provider limit, preview a timed continuation
and submit the confirmed command with `aura background`.

Submission only confirms that the launcher started. It prints a unique
private log path for startup errors and subsequent output. Check that the
epic appears in `aura list` before relying on `watch`. Inspect the log if
there is no new session. Keep the log private and remove it when no longer
needed. It can contain findings and paths.

Keep the machine awake and the user session available. Closing the terminal
does not send a hangup to the new session. Logging out, a host policy that
stops descendant processes, a shutdown or a reboot can still end the job.
There is no automatic restart or grant extension. Inspect `status` and use
`recover` after an interruption.

## Limit provider calls by reported usage

Use `--session-tokens N` on `do` or `auto` to stop starting new provider
calls once this invocation reports N tokens across Operators and Reviewers.
A shared review counts once. Cached input is included once. The existing
`--tokens` option still tightens the project’s Operator threshold for
a new epic, which persists across invocations. Both limits can apply.

```sh
aura auto 43 --hours 2 --allow src/parser.py --session-tokens 80000
```

The example checks reported usage before each Operator wave, Reviewer
session and correction. A wave or a single call can exceed the threshold.
Missing usage blocks further calls when the threshold is set. Verification
and integration of already approved candidates can still finish. If review
is pending, resume with a fresh authorization and a new session threshold
to reuse the candidate. AURA cannot measure remaining subscription time
or enforce a provider billing cap.

## Retry or resume one task

Inspect `aura status EPIC` and the private evidence first. Run `aura recover
EPIC` if a runner stopped without finalizing its state. Choose the narrowest
operation that fits the evidence.

| Situation | Command | Execution authorized |
| --- | --- | --- |
| Failed Operator, no candidate output | `aura retry` | One Operator attempt and candidate verification |
| Interrupted or failed verification | [`aura reverify`](guide.md#recover-an-interrupted-verification) | One verifier-only check |
| Verified candidate awaiting review | `aura resume` | One independent review, then integration and combined verification on approval |
| Verified candidate with changes requested | `aura correct` | One correction, verification and independent review, then integration and combined verification on approval |

Supply the task and a profile, or hours and a positive session threshold. The first invocation prints a JSON preview. Inspect the paths,
models, evidence, prior usage and permissions. Repeat the command with
`--confirm` and its full `receipt` value to authorize it. The receipt binds
the plan and current workflow state. A stale receipt cannot start another
attempt. All three commands require scoped approvals, current issue revisions
and a compatible autonomous policy.

For example, after [renewing the failed login](guide.md#renew-a-login),
preview one fresh attempt. The numbers below are examples.

```sh
aura retry 42 issue --hours 0.5 --session-tokens 200000
```

If `acknowledge_unknown` is true, the previous attempt may already have
consumed tokens. Only proceed if the owner accepts that uncertainty. Add
`--accept-unknown` to the confirmation in that case alone.

```sh
aura retry 42 issue --hours 0.5 --session-tokens 200000 --confirm DIGEST --accept-unknown
```

This exception applies to the missing epic usage of that one failed
Operator run for one launch. The original receipt, attempt count, estimated
cost and unknown consumption remain. Known threshold exhaustion, other
unmetered attempts under an epic limit, daily limits and attempt limits
still block dispatch. Later ordinary waves can still be blocked by the
unknown. An authentication hint never grants this exception. A trusted
adapter must explicitly [permit the retry](guide.md#trusted-project-policies-api-v1).

Retry requires the original base to remain the workflow head, a final
Operator failure manifest, an empty partial output and no patch. Corrections
and reference reuse are excluded. It stops before review. To review a
verified candidate, use a separate preview and its own receipt.

```sh
aura resume 42 issue --hours 0.5 --session-tokens 200000 --draft
aura resume 42 issue --hours 0.5 --session-tokens 200000 --draft --confirm DIGEST
```

Resume never dispatches an Operator or requests automatic corrections.
It leaves siblings untouched. Draft publication requires all other
assignments to be integrated and still runs the normal publication gates.
An existing verdict requires inspection, not an automatic second opinion.
Use `auto` for broader continuation only when all eligible work is authorized.

### Interpret a review stop

The Reviewer must identify the violated requirement, a failure scenario and
a regression check for a correctable defect. For example, a new log entry
that skips an existing mandatory redaction step can receive
`changes_requested` when the correction fits the approved scope.
Choosing which data may be logged requires an owner decision and receives
`blocked`. Missing evidence or uncertainty also takes precedence over a
correctable finding. Inspect the private findings for the specific question.

`aura status` shows a human decision and an exhausted Operator attempt limit
independently. Remaining tokens cannot resolve either. A blocked review
stays blocked across upgrades. Neither `correct` nor `--correct-once`
overrides it.

### Diagnose an empty patch

If an Operator exits successfully without producing a diff for a scoped
assignment, AURA records `no_changes` and stops before verification, review
or publication. The attempt and reported usage still count. Inspect the
private worker log and run [the full readiness check](guide.md#check-local-readiness)
before considering further work. An empty patch alone cannot establish
the cause or authorize another attempt.

For older `scope_blocked` results at the scope stage, `aura status` shows
`no_changes` when the saved digest matches an empty patch and the file is
still empty. The original manifest and workflow state remain unchanged.

### Correct a reviewed candidate

```sh
aura correct 42 issue --profile standard
aura correct 42 issue --profile standard --confirm DIGEST
```

AURA checks the original review and candidate against the current head.
The Operator receives the previous patch and findings as references.
The earlier attempt stays on the ledger. A hard one-attempt limit prevents
correction. For new work with `--correct-once`, allow two attempts per task
and enough epic and daily capacity before planning. AURA checks these
limits up front and again at dispatch.

### Wait for a provider limit

When one identifiable role hits a quota or rate limit, the default workflow
in an interactive terminal asks for a delay and shows the proposed new
grant. Check the reset time with your provider. Enter the delay in minutes
(1 to 10,080), then type `yes` to continue once. An unmetered Operator
retry requires typing `accept unknown` instead. Enter alone stops.
AURA has no reliable reset timestamp and sends no polling requests.
This timer covers only provider calls managed by the running AURA workflow.
It cannot resume a separate Codex conversation, a reviewer launched outside
AURA or a host permission check.

For noninteractive runs and trusted adapters, inspect the warning and use
the same delay on the preview and confirmation. For example, to wait an
hour before reviewing the existing candidate, run

```sh
aura resume 42 issue --profile standard --wait-minutes 60
aura resume 42 issue --profile standard --wait-minutes 60 --confirm DIGEST
```

Use `retry` for an eligible failed Operator. It still stops after candidate
verification. AURA releases the workflow lock during the wait. Keep the
host awake and the launcher running. Use `aura cancel EPIC` to stop a
live wait from another terminal, or Ctrl-C in the foreground. The timer
holds no execution grant. `aura status EPIC --json` reports a separate
`wait` object with the task, action, ID and estimated UTC wake time.
`watch` follows the transition into execution. A stale timer file is
ignored after a crash.
The new deadline starts on wake. AURA checks the receipt, scope, policy,
evidence and applicable limits again. A changed workflow or another
provider failure stops continuation. Waiting cannot renew a project budget,
authorize a partial patch or repair an expired login.

## Observe and stop a session

From a second terminal in the project use these commands.

```sh
aura status 43 --json
aura watch 43 --interval 2
aura cancel 43
aura recover 43
```

Status shows the latest session, time remaining while active, dependencies,
attempts, stage, review verdict and suggested next action. The JSON summary
uses schema 1. It excludes prompts, raw errors, patches, findings, account
identifiers and log paths. It still includes repository and task names,
commit IDs and the PR URL. Treat it as project data. The lower-level
`workflow.py status` command still prints private state.

For new sessions, `session.usage` shows Operator attempts, Reviewer
sessions, combined tokens and unmetered calls belonging to that invocation.
`session.token_stop` records a skipped call because usage was missing or
the threshold was reached.

`combined_usage` sums reported Operator and Reviewer usage across grants
and guided work. `difference_from_initial` subtracts known usage from the
first session threshold. It is a historical comparison and may be negative.
It is null when that threshold was absent or any usage is unknown. A new
grant does not reset cumulative usage. Each attempt with missing telemetry
contributes to `unknown_usage`. The latest Operator `telemetry` distinguishes
pending work under an active grant, unavailable reports and reported usage,
including a valid zero.

Each task's `operator_usage` counts all attempts. `repeat_usage` is the
subset after the first attempt, including corrections. Both include
cached input in reported tokens and count unmetered attempts separately.
For metered calls, `cached_input_tokens` is null (shown as unknown) if
any turn lacks a reliable cache count. An explicit zero remains zero.
With zero input the cached subset is also zero. Cache uncertainty alone
doesn't affect limits on total input plus output. Older releases sometimes
recorded missing counts as zero. AURA preserves those recorded values.
A shared Reviewer session counts once at epic level. These figures cannot
establish the fraction of a provider allowance consumed.

A failed provider call may add an `operator_hint` or `reviewer_hint`.
AURA recognizes selected login, model access, quota and rate limit messages
in the final 64 KiB of diagnostics. Hints can be wrong or missing. Check
the relevant slot or host login with `aura doctor --full` and confirm
model and allowance with the provider. A failed review retains its
verified patch. Resume with a new grant to retry the review without
repeating the Operator.

Watch follows a live wait or autonomous session until its local lease ends. Add
`--json` for one JSON object per changed snapshot. Stopping the observer
does not interrupt work. The displayed countdown uses the host clock.
The execution deadline uses monotonic time.

Cancel targets the current execution or pending wait for that epic. It never
signals a PID from state. Allow time for child and container cleanup.
A remote request already sent can still complete. Inspect the remote
before retrying a publication with an uncertain result.

Recover takes the exclusive epic lock. It checks stranded runs against
their original approval and actual candidate bytes, retaining valid
completed candidates for review. An incomplete verification stays blocked.
It never dispatches, accepts or publishes. Repeat `auto` with a fresh
duration and scope to continue eligible work after recovery.

A runner inherits the epic lock and can finish after its coordinator exits.
A terminal or host session can also terminate both processes. A Docker
container can outlive them. Its exit code cannot replace a durable runner
result. AURA does not restart an expired or interrupted grant. For long runs
use a [background session](#keep-working-after-closing-a-terminal) and monitor separately.

After diagnosing an interruption or transient verification failure, use
[`aura reverify EPIC TASK`](guide.md#recover-an-interrupted-verification)
for one explicit check of the same eligible candidate. A successful recheck
still needs review and combined verification. An autonomous session never
starts this retry.

Once all assignments are integrated, run
[`aura evidence EPIC`](guide.md#check-a-completed-epic-locally) to validate
the local history and emit a receipt without publishing.

## Trust boundaries

Only list ordinary non-executable files. AURA checks actual Git paths and
modes before verifying newly generated autonomous patches and again on
integration and draft publication. It rejects deletions, symlinks, executable
changes, hidden paths and common control files. These checks constrain
candidate changes. They do not limit reads or temporary writes inside the
Operator's isolated workspace. A permitted source file can still affect
build behavior. Verifiers use Docker's default networking unless the project
opts into [offline verification](guide.md#offline-verification) before planning.

A separate host Codex session runs read-only with no interactive approvals.
It inspects private evidence and is instructed to block architectural,
security, permission, dependency and licensing decisions. Model judgment
can miss semantic risks. Exclude sensitive work and use project-specific
policy for stronger controls. Trust the host, state owner, image and provider.
No automatic merges, deployments or permission grants are implemented.

## Review and recovery

The Operator receives a short note describing the disposable snapshot,
temporary storage, configured shell restrictions and independent verifier.
The verifier's network mode is separate from shell network access. AURA
does not probe the network or assume build tools are installed.

The Reviewer receives a navigation index for each candidate with its pinned
base, patch digest and up to 12 changed paths. The path preview is bounded
to 768 JSON characters. Unavailable inventories can be omitted. All hints
and logs are untrusted. Reviewers must check the complete patch, assignment,
affected code, tests and verifier evidence. They can search large worker
logs selectively and expand the search when evidence conflicts. The index
cannot grant approval or replace a check.

Guided and unattended integration require an approved structured verdict
for the exact run, base, assignment, issue revision, result and patch.
A successful Reviewer exit alone is insufficient. The host Codex CLI must
support ephemeral exec with JSON schema and last-message output.
Interactive reviewer sessions remain available for investigation.

For an older unpublished workflow, run `aura review EPIC TASK` for each
candidate lacking evidence, including already integrated tasks. Missing
original evidence requires archival and replanning. Older approval hashes
are preserved. Do not downgrade a live workflow to helpers that predate
the review gate.

After interruption, inspect `aura status EPIC` and use `aura recover EPIC`.
Check eligibility for verifier-only recovery before approving another Operator.
Inspect changes-requested findings before retrying. If a target or issue
moved, archive and replan. If publication was interrupted, check the branch
and PR before rerunning with the same authorized head. A response mismatch
can mean a write already happened.
