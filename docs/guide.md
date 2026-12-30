# Installation and workflow reference

## Short commands

In a trusted AURA checkout, put the launcher on your PATH once.

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/aura" ~/.local/bin/aura
```

From a trusted project with a committed `.aura/verify.sh`, add
`.aura/project.json` with settings like these. Project adapters are optional.

```json
{
  "github": "owner/project",
  "target": "main",
  "image": "project-aura:local",
  "volume_prefix": "project-aura-operator-"
}
```

Run `aura install` to generate or restore `.aura/aura.lock`. Commit the lock.
AURA reads the locked helpers from the launcher checkout and verifies their
digests and policy API offline. Install records local trust for a project's
optional Python adapter. Review that file and its imports before installing.
Adapters provide `prepare_host()` and `run_aura(directory, args)` and can use
the public issue, workflow and role action lists in `commands.py`.

Run `aura doctor` to check the host after building the image and configuring
the login volumes below. Use `aura verify` for offline integrity checks.
Use `aura update` for upstream main or `aura update 0.7.0` for a published
version tag. Review and commit the new lock. `aura rollback` restores the
previous local lock. The launcher itself follows its trusted checkout.

To test an unreleased revision, use a disposable consumer checkout with
a separate private state directory. Review the full commit from the
trusted AURA checkout before executing its helpers. The launcher prints
the locked commit prefix alongside the version so builds sharing a
version number remain distinguishable.

```sh
export XDG_STATE_HOME="$(mktemp -d)"
revision=$(git -C /path/to/aura rev-parse HEAD)
aura update --local "$revision"
# For a reviewed adapter, run aura install before verify.
aura verify
# Exercise the new lock here. Restore the prior lock if one existed.
aura rollback
```

Local updates require the exact 40-character commit ID. They use the
launcher checkout and do not request an upstream update. An unpublished
commit may be unavailable to other contributors or CI. Avoid committing
a development lock to a shared project. Rollback restores helper selection
only. Keep the same state directory for the commands in this example.
If the project uses an adapter, review it and run `aura install` in the
temporary state directory before exercising the new lock.

The launcher creates `aura-projects` and its per-checkout directory under
the state root with mode `0700`, including during local updates. It refuses
symlinks, foreign ownership and group or other write access for background
logs and new private metadata. If a previous launcher created an unsafe
directory, inspect the reported path, ownership and contents before restoring
private permissions. AURA leaves existing permissions unchanged.

For epic 42, prepare plan.json and run each step when approved.

```sh
aura preview 42
aura create-issues 42
aura plan 42
aura approve 42 parser
aura approve 42 docs --slot 2
aura run 42
aura status 42
aura review 42 parser
aura accept 42 parser
```

Repeat review and acceptance for each task. Use `aura publish 42` after
reviewing the combined result. Acceptance and publication show the diff
and require interactive confirmation. The launcher supplies the reviewed
digest to the workflow. Use `aura help` for the command list.

## Check local readiness

Run from the target checkout after setting up the image and login volumes.

```sh
aura doctor
aura doctor --full --slot 1 --slot 2
```

The basic check validates configuration, host tools, local rootless Docker
and image availability. The full check defaults to slot 1 and also checks
for a verifier on the local target branch, required Codex CLI flags and
local login status for the host Reviewer and each selected Operator. It
runs the trusted adapter's host setup, if configured, to use the same
volume locks as dispatch. Busy slots fail the check. Diagnostics from
login commands stay private.

Each slot probe uses the pinned local image with networking disabled and
the existing login volume mounted read-only. Once a slot passes, a separate
offline container runs `codex sandbox -- true` and a sandboxed scratch write.
It has an empty temporary Codex home, no login volume and no project mount.
Neither check runs an assignment or requests model inference.

A failed shell probe makes `doctor --full` exit nonzero. Inspect the host and
image configuration before dispatch. Renewing a login cannot fix a namespace
denial. Keep Docker's default filter unless the owner explicitly approves the
[filtered nested Operator profile](sandbox.md). Use `--full --epic ID` to
check a planned workflow's pinned Operator settings, including adapters.
The nested profile repeats the offline shell check before reserving work.
Run the default check explicitly before authorizing work.

A local login can still be expired. The probe cannot establish account
quota, model access, verifier success or GitHub write permissions. A full
check also returns nonzero if any selected slot or the Reviewer fails.

## Run one GitHub issue

Use an existing open issue with a title and description. Inspect both before
approval. Its number identifies the local workflow, and its one task is
named `issue`. No parent issue, child, marker or plan file is needed.

```sh
aura plan 42 --single-issue
aura approve 42 issue --allow src/parser.py --allow tests/test_parser.py
aura auto 42 --hours 1 --session-tokens 300000 --draft --preview
```

Check the preview and remove `--preview` to grant execution. Omit `--draft`
for local integration only. Preview applies to existing plans. It checks
approvals, policy, live issue revisions and existing integration evidence.
It shows the effective models, files, limits and rights. It does not reserve
capacity, test provider access or guarantee that dispatch will succeed.
A changed issue requires a new plan. Custom adapters must opt into
[single-issue intake](#trusted-project-policies-api-v1).

## Renew a login

Use `aura status EPIC` to identify the failed role. Authentication hints
come from diagnostics and can be stale. Check the trusted project settings
and image, then run only the command for the affected login in a private
interactive terminal.

```sh
aura login --slot 2
aura login --reviewer
```

The first command takes the Operator volume lock and runs device login in
the configured local image with only the existing slot mounted. The second
runs device login on the host. Keep device codes private. Each command
checks the selected login locally. Neither resumes work or clears budget
blocks. The [continuation guide](autonomy.md#retry-or-resume-one-task)
explains how to request a new attempt.

## Keep small assignments economical

Choose the profile during approval. Issue authors cannot select models.
For example, use the regular Operator for the parser and the simple Operator
for documentation. Both use the same project policy and verification.

```sh
aura plan 42 --tokens 500000
aura approve 42 parser
aura approve 42 docs --simple --slot 2
aura run 42
aura review 42 parser docs
```

- Set `simple_operator` in `.aura/config.json` to an economical model available
  on your account. It defaults to `gpt-6.1-sol` with low effort. The plan
  pins both profiles. Use `aura plan 42 --model MODEL` to override the regular
  Operator. Check model availability and pricing with your provider.
- The positive `--tokens` threshold can tighten a project ceiling. It covers
  Operator input (including cached tokens) and output. A wave can exceed it.
  See `aura status 42` before approving a retry. Interactive retries also
  show usage and ask for confirmation. Automation should present status
  before requesting human approval.
- Share one fresh structured Codex review across small related candidates on the
  same base. Inspect each verdict and accept or reject each patch separately.
- After rejection or failed verification, `aura approve 42 docs --simple --reuse`
  gives the next Operator the previous patch as an optional untrusted file.
  AURA checks the base and digest. The new session receives the assignment
  and current feedback without the previous transcript. Omit `--reuse` to
  start clean. The full resulting diff still goes through verification.

## Install from a local checkout

Run these commands from the AURA checkout.

```sh
codex plugin marketplace add .
codex plugin add aura@aura-dev
```

Open Codex in your target project. Ask it to use the AURA setup skill to
inspect your build and CI configuration and generate a matching worker image
and verification command. You can also install `skills/aura/` and
`skills/aura-review/` as standalone Codex skills.

The **Coordinator** uses the AURA skill to plan and delegate. The **Operator**
runs in rootless Docker through the Python runner. The **Reviewer** uses the
AURA review skill in a fresh Codex session to check the Operator's patch and
verification evidence against the approved assignment.

## Choose models by role

Edit [the example configuration](../skills/aura/config.example.json) after copying it
to `.aura/config.json` at the root of your target checkout. Setup creates this
file for new projects. Run interactive sessions from that root. Other commands
use the directory passed to `--repo` (default current directory).

Each role accepts `model` and `reasoning_effort`. Use a level supported by the
selected model. The file is optional and partial overrides are supported.
Explicit CLI flags take precedence over project values, then built-in defaults.
Keep credentials out of this shared file.

`dispatch.jobs` sets parallelism for batches and durable workflows (1–16, default 2).
`dispatch.retries` sets the durable workflow's additional attempts after Docker
creation failures (0–5, default 0). A plan saves its Operator and dispatch defaults at
creation. Later edits apply to new plans. Use `dispatch --jobs` or `--retries`
to override concurrency or retries for one wave.

With the plugin installed, run the session helper from the target checkout.
Use the installed helper path if the project has no local copy yet.

```sh
python3 .aura/session.py coordinator "Decompose issue #42 and preview the plan"
python3 .aura/session.py reviewer "Review /private/run/assignment.md against /private/run/"
```

By default each command opens a fresh GPT-6.3 Astra session with high reasoning effort.
The reviewer starts with a read-only sandbox. Invoking a skill in an existing
chat uses that chat's model. Override either session with `--model` and
`--reasoning-effort`.

By default new Operators use `gpt-6.2-sol` with medium effort. For harder work append
`--model gpt-6.2-sol --reasoning-effort high` to `run.py`, `parallel.py`, or
`workflow.py ... plan`. Check the worker account has access to the selected
model. Status shows the planned `worker` settings. Each result records
`requested_worker`, the settings sent to Codex. Check the worker log for
runtime confirmation when available. Legacy plans inherit container defaults.
Refresh all helper files together when upgrading.

## Offline verification

For projects that bundle all test dependencies in the trusted image or
repository, merge this setting into `.aura/config.json` before planning.

```json
{"verification": {"network": "none"}}
```

AURA runs candidate checks, explicit reverification and combined checks
with Docker's `--network=none`. Test the verifier on a committed baseline
first. A missing dependency should fail the check. AURA will never enable
network access automatically after failure. The setting does not affect
the Operator container, host Reviewer, GitHub access or image construction.

The default is `"default"`, which leaves Docker's network selection alone.
Durable plans pin this value. Start a new plan to change the setting.
Older releases reject the new config section. Omit it when sharing default
settings with older installations. The current smoke harness checks that
the offline verifier sees only the loopback interface.

## First project

In Codex, ask “Use AURA to set up this repository and smoke-test its worker
with the same verification command our CI uses.” Review and commit the
generated files. From the target checkout, build the image and log in once.

```sh
docker build -t project-aura:local -f .aura/Dockerfile .
docker volume create project-aura-operator-1
docker run --rm -it --user 1000:1000 --env CODEX_HOME=/codex-home \
  --mount type=volume,source=project-aura-operator-1,target=/codex-home \
  --entrypoint codex project-aura:local login --device-auth
```

For day-to-day work, give the Coordinator an epic and ask for linked
assignments with dependencies and acceptance criteria. After execution approval,
dispatch each ready assignment, then give its result directory to a fresh
Reviewer session. Address findings, verify the integrated epic, and approve
publication before opening the PR. The repository owner decides when to merge.

## Run an assignment

After building the project's worker image and committing the generated project
configuration, authenticate Codex in a dedicated Docker volume mounted at `/codex-home`
with `CODEX_HOME=/codex-home`. The image should pre-create that directory
owned by UID 1000 so Docker can initialize the volume with that ownership.
Use a local rootless Docker daemon. The
runner uses the configured Codex CLI's sandbox and writes the base SHA, logs,
and a binary-capable patch under the new output directory.

```sh
python3 .aura/run.py --base HEAD --image project-aura:local \
  --auth-volume project-aura-operator-1 --task /path/to/assignment.md \
  --output /path/to/new-output
```

The snapshot comes from a committed Git tree. Repositories requiring submodules,
Git LFS content, or Git history during builds need an adapted setup. Review the
patch and logs before publication. Keep the output directory private because logs and diffs can contain project data.

Use the durable epic workflow below to record approvals and review decisions across sessions.

## Review an assignment

In a fresh Codex session, invoke `$aura-review` with the approved assignment,
the project checkout, and the runner output directory. The Reviewer checks
the patch against the pinned base, reports findings and verification gaps,
and returns a verdict for human review. Interactive sessions are advisory.
Use `aura review EPIC TASK...` to record durable verdicts. This command runs
a fresh, noninteractive, read-only host Codex process. Review findings stay
in private workflow state. A blocked or changes-requested verdict prevents
integration. Use `aura reject` to return a candidate for rework.

## Turn an epic into issues

Ask the Coordinator to “break issue #42 into assignments and show me the
issue preview.” It uses the bundled `issues.py` helper to render the breakdown
offline. Once you approve creating issues, it uses the host's authenticated
GitHub CLI to create the missing issues and return their URLs. Each issue
references the epic and is attached as a native GitHub sub-issue. Publishers on the same host and state directory share an exclusive epic lock. After a partial
failure, retry the same plan. Approval to run the Operators is separate.

Run the offline intake tests with `python3 -m unittest discover -s tests`.

## Run independent assignments in parallel

Select approved tasks whose prerequisites are already in the base commit.
Prepare a separate authenticated volume for each Operator using the login
instructions above. Reserve each volume for this batch until it finishes.

```sh
python3 .aura/parallel.py --repo . --base HEAD --image project-aura:local \
  --jobs 2 --output /tmp/aura-batch-001 \
  --assignment docs.md project-aura-operator-1 \
  --assignment parser.md project-aura-operator-2
```

The batch resolves the worker image tag once and sends the same immutable ID to every assignment. Each assignment gets its own snapshot, verifier and output directory. A failed
assignment makes the batch exit nonzero. Other assignments finish normally.
Review successful patches and run project checks on the combined changes
before dispatching the next wave. Workers sharing the same local state directory hold exclusive volume and active-assignment locks.

## Requirements and trust

The host needs Linux, Python 3.9+, Git, and a local rootless Docker Engine
reachable through a Unix socket. GitHub operations use GitHub.com and the host
GitHub CLI with `gh api --paginate` (including gh 2.45). Publication also
needs Git HTTPS credentials for the approved repository. The worker image
needs Git, tar, sh, GNU timeout, a pinned Codex CLI, and project build tools.

Choose a trusted worker image. The Operator receives the writable Codex home
needed for login. Use a dedicated account/volume appropriate for the project.
The runner resolves a tag to its immutable image ID for both stages. For
multi-assignment approvals the durable workflow pins that ID at planning time.
All helpers use the same private state directory under
`$XDG_STATE_HOME/aura` (default `~/.local/state/aura`). Keep one state
directory per coordinating OS user on a local filesystem. Back it up privately.
Issue publication journals use this directory to remember issue numbers and
interruptions. If a journal reports an unresolved identity, inspect existing
issues and restore the original marker on the correct issue before retrying.
For a pending create, use the same `issues.py --repo OWNER/REPO --epic NUMBER --plan FILE`
arguments with one of these actions. Both check open and closed GitHub issues
and update only the local journal under the publisher lock.

- `--reconcile ID --adopt NUMBER` records an existing issue whose title, body,
  and assignment marker match the approved plan. Restore the original approved
  contents first if they were edited.
- `--reconcile ID --confirm-absent` clears the pending attempt after you have
  confirmed that GitHub did not create an issue. A matching marker or matching
  title and body blocks this action.

Resume with `--publish`.

Workers receive the exact Git tree objects without history. AURA rejects
submodule snapshots. LFS pointer files need project-specific hydration.
The original verifier is read from the policy commit. It runs from the
patched project root. Review the verifier's dependencies, tests and build
files whenever they change. A successful worker always leaves its candidate
patch, including on verification failure. Inspect `result.json` for the
outcome, input and patch hashes, image ID, base and verification-policy commit.

Host-side Git tree inspection streams records under the stage deadline and output budget.
Stages default to one hour, 128 MiB of emitted output per stage and a 2 GiB
temporary workspace. Adjust the deadline and output budget with `--timeout`
and `--max-bytes`. A timeout or oversized result fails the run. Review raw
output privately. Assignment text, patches and logs can reproduce sensitive
source data. Share a reviewed summary and hashes when raw artifacts are unnecessary.

## Durable epic workflow

Copy all Python helpers from `skills/aura/` together into `.aura/`, or
run them directly from a trusted AURA installation. Use an ordered JSON plan.
Each item needs `id`, `title`, `scope`, `acceptance`, `verification` and optional
`depends_on` containing earlier IDs. Preview the plan with `issues.py` and
obtain approval before using its `--publish` option.

The following example assumes the issues have been published and the local
base matches the target branch. Omit `--from-issues` for local assignments.
An explicit integer `issue` field also binds a task to its GitHub revision.

```sh
flow() { python3 .aura/workflow.py --github OWNER/REPO --epic 42 "$@"; }
flow plan --repo . --base HEAD --target develop --image project-aura:local --plan plan.json --from-issues
flow approve parser --volume project-aura-operator-1
flow dispatch --jobs 2 --retries 1
flow status
```

Planning prints the private epic directory. Status lists the run directory
for each assignment. Give the candidate patch, result manifest, assignment,
and logs to an independent Reviewer. Verify the patch digest and review
evidence before recording acceptance.

```sh
flow review parser
flow accept parser --patch-sha256 REVIEWED_SHA256
flow dispatch --jobs 2
flow status
flow publish --approved-head REVIEWED_INTEGRATED_COMMIT
```

Each dispatch processes a wave of approved tasks with integrated prerequisites.
Accept applies the patch to an isolated Git index and verifies the combined
commit in Docker. A conflict or failed check keeps the previous head intact.
Use `reject ID --reason TEXT` and a fresh approval to rework a candidate.
Automatic retries cover confirmed Operator container creation failures, up
to the requested count. Each attempt keeps separate artifacts. The host
records the approving OS user, time, assignment, image and revision. Users
who can write this private state are trusted coordinators.

### Recover an interrupted verification

After a host interruption, inspect the epic and wait for any surviving
runner to release the epic lock. Use the project's trusted launcher.

```sh
aura recover 42
aura status 42
```

A completed, consistent pass goes to independent review. If the task is
interrupted or failed, inspect the original evidence and resolve the
infrastructure problem. Check that the earlier verifier has stopped.
When the runner saved an intact verification checkpoint, request one fresh
check of that candidate with `aura reverify 42 parser`. This uses the
pinned verifier and image without an Operator, login volume or provider call.
It can also recheck a completed `verification_failed` result.

For interrupted verification AURA requires a versioned verification stage
with no exit code, the original dispatch record, approval, current issue
revision when applicable, exact file scope, original base and tree,
assignment, nonempty patch, inventory and both logs. The interrupted
verification log may be empty. An unscoped interruption or missing evidence
blocks this path. Do not edit the evidence or substitute a manual test run.

Fresh evidence goes under `recheck/`. A pass returns the task to independent
review. The Reviewer must inspect both runs. Combined verification still
applies. If the recheck itself was interrupted, run `recover` to reconcile
any completed result. A missing or failed recheck requires investigation
and fresh execution approval or replanning. No second recheck is automatic
or authorized by the first.

Publication replays the reviewed patches against the integration history
and validates the combined verifier reports. It checks the remote target,
the generated feature branch and existing PRs before writing. A create-only
Git lease prevents updating an existing feature branch, even if another
writer creates it while AURA is publishing. The PR receipt must match the
approved head, target SHA, repositories, branch names and draft setting.
Repeating a completed publication returns the saved URL locally. It does
not refresh the PR state. Legacy publication intents without a recorded
URL may have reached GitHub. Inspect the branch and PR before using
`aura reconcile-pr EPIC --confirm-absent` if no PR exists.

If the response to a PR creation is lost, retry the same publication.
AURA adopts a matching open PR without creating a second one. If GitHub
reports no match, inspect GitHub directly, including closed PRs. Only
after confirming the request had no effect, run
`aura reconcile-pr EPIC --confirm-absent`. This checks again and changes
only the local journal. A new publication authorization is still required.
AURA refuses a conflicting or ambiguous PR history. The repository owner controls merge. For a changed target
or revised issue, run `aura archive` to retain the old evidence and plan again.
Locks and journals coordinate processes sharing one host/user/state directory.
Coordinate separate machines explicitly.

## Check a completed epic locally

Run `aura evidence 42` to validate all recorded approvals, review verdicts,
candidate evidence and combined verifier reports. The command walks back
from the saved head and applies each patch to its recorded parent in a
temporary Git index. Every resulting tree must match the integrated commit.
The check also verifies that each candidate was produced on an earlier
point in the chain that already contained all of its prerequisites.
If any task is incomplete or a check fails, the command exits unsuccessfully
without emitting a receipt.

When resuming an epic, AURA checks the integrated portion before launching
a guided wave, accepting a patch, repeating verification or starting an
autonomous session. This prevents a legacy integration without recorded
review from becoming the base for new work. Run `aura review EPIC TASK`
for an older integrated assignment with intact evidence and a missing
verdict. If original evidence has changed, investigate before replanning.

Schema 1 JSON includes the base and head commit IDs and one entry per
integration in commit order. Each entry identifies the commit, parent,
tree, original candidate base, assignment and patch digests, original
runner report digest, evidence digest, review record digest, recheck flag
and combined verifier report and log digests. Older integrations can have
a null combined log digest. The review digest covers the local record
including findings. The text of those findings stays private.

The receipt omits prompts, filenames, account details, paths, URLs,
task names, raw logs and repository names. Hashes can still identify a
repository or known inputs. Inspect the JSON before sharing it. This is
a consistency check of trusted local records. Anyone able to rewrite
those records could also replace the hashes. The command does not rerun
tests, contact GitHub or attest to the current PR state.

## Trusted project policies (API v1)

A trusted host launcher can subclass `workflow.Policy`, give it a stable,
project-specific `name`, and call `workflow.main(policy)` with the usual CLI
arguments. Pass the same renderer to `issues.main(render_issues=policy.render_issues)`
for preview, creation and recovery. Keep the launcher outside worker control.
AURA never imports policy code from a task, plan or candidate. Bump the name
when behavior changes and archive and replan affected workflows.

| Hook | Contract |
| --- | --- |
| `render_issues(repo, epic, tasks)` | Yield one marker, title and body tuple per assignment in order. |
| `validate_issue(repo, number, title, body)` | Validate the open issue and return its stable revision digest. Rechecked at approval, dispatch, explicit reverification, integration and publication. |
| `task_bytes(task)` | Return deterministic bytes for both approval and execution, including any review feedback. |
| `configure_operator()` | Return `workflow.OperatorOptions` for the worker only. Options are pinned at planning. |
| `before_dispatch(state, key, task)` | Check each eligible task before reserving a wave, including retries. |
| `validate_candidate(root, state, key, task, patch, approved_hash)` | Check the exact verified bytes before applying them to the integrated head. |
| `before_publish(state, approved_head)` | Check the reviewed head after target validation and before push. |

Two optional hooks extend the existing contract. Adapters using the
short CLI should forward `retry` and `resume` to the same workflow and
policy as `auto`. Preserve the supplied options, especially `--preview`
and `--confirm`.

- `single_issue(repo, number)` returns a mapping with the existing issue's
  integer `number`, open `state`, `title` and `body`. Reject pull requests
  and enforce project intake rules here. This path skips issue rendering.
  AURA still calls `validate_issue` to pin and recheck the revision.
- `authorize_unmetered_retry(state, grant)` must return exactly `True` in
  addition to normal session approval. Inspect `grant["continuation"]`
  for the selected task, run, evidence, cumulative usage and new authority.
  Missing hooks deny the corresponding operation. Keep both session hooks
  free of side effects because preview and confirmation each invoke them.

Treat state and task dictionaries as read-only. Raise `ValueError` on refusal.
Default hooks preserve the standard workflow. Operator options include a
read-only image, home tmpfs and isolated Codex configuration. Use
[the filtered profile](sandbox.md) for approved nested sandbox execution.
The legacy `nested_bubblewrap` switch removes Docker's seccomp filter for
the Operator and cannot be combined with the filtered profile. Verification
retains Docker's default filter.

### Adapter autonomy API 1

An existing adapter keeps its guided behavior. To support `aura auto EPIC`,
review the adapter and its imports, change the policy name for new plans
and explicitly enable the contract in the trusted adapter module. Retain
the adapter's `prepare_host()` and `run_aura(directory, args)` routes.
Forward `auto` with its exact `args.options` to `workflow.main` using the
same project policy, repository and epic as guided execution.

This example extends a project policy that already binds approved issues,
validates candidate paths and pins isolated Codex in `configure_operator()`.
It allows local integration only, with one Operator at a time.

```python
AUTONOMY_API = 1

class ProjectPolicy(ExistingPolicy):
    name = "project-v2"

    def authorize_session(self, state, grant):
        return (
            state["target"] == "develop"
            and grant["hours"] <= 2
            and grant["jobs"] == 1
            and not grant["draft"]
            and not grant["correct_once"]
            and 0 < (grant["session_tokens"] or 0) <= 80000
            and all(task["issue"] and task["revision"] for task in state["tasks"].values())
        )
```

The hook receives copies of the saved state and proposed grant before
the session is recorded or any work starts. Only the boolean `True` permits
execution. A policy can also raise `ValueError` with a safe explanation.
A grant identifies the policy, repository, epic, target, base, current
head, paths, approvals, duration, parallelism and optional actions.
Review these inputs against project rules on every invocation, including
resumption. Keep account checks and external side effects out of the hook.

Use a current plan with a distinct policy name and explicit `--allow`
at approval for every assignment. Pinned Operator options must include
`isolated_codex=True`. AURA checks the policy name, Operator flags and
execution approval hashes. Existing issue checks, dispatch, integration
and publication vetoes remain active. `do` and `auto --plan` cannot create
local plans through adapters. The project still owns its planning process.

Before enabling this on a real project, test denied grants, stale issues,
corrections, cancellation, recovery and publication vetoes with synthetic
inputs. Adapter code is trusted host code. Its local registration covers
the adapter file and project settings, and does not pin transitive imports.

## Durable workflow budget

Set integer fields in `limits` in the project config before planning. Plans
pin these limits. Zero disables optional ceilings. The defaults for
`stage_seconds` and `max_bytes` are 3600 and 134217728. Both must be positive.
They also apply to combined verification.

- `attempts_per_task`, `attempts_per_epic` and `attempts_per_day` count reserved
  Operator runs, including retries, rejected work and interrupted runs.
  For new projects that want one implementation and one possible correction,
  set `attempts_per_task` to 2 before planning. An earlier failed attempt
  also consumes a slot. Authorize automatic correction with `--correct-once`
  only when appropriate. See [review stops](autonomy.md#interpret-a-review-stop).
- `attempt_cost_cents` is your estimate for one attempt. Set it above zero
  to use `epic_budget_cents` or `daily_budget_cents`. These constrain estimated
  spending. Actual provider charges can differ.
- `tokens_per_epic` and `tokens_per_day` stop further waves at the threshold
  or when prior usage is missing. In-flight work can exceed the threshold.
  Status reports Operator input plus output tokens from Codex JSONL. Cached
  input is already included. Logs are advisory and cannot establish billing.

The host reserves the full eligible wave before launching it. When a limit
blocks it, approve fewer tasks in a new plan or wait for the next UTC day for
a daily limit. Reservations survive failed starts. Daily records share the
private state directory across epics. Keep run evidence there. Limits cover
durable dispatch, excluding standalone runners and interactive role sessions.

### Reading the usage summary

`aura status EPIC --json` separates Operator `usage` from `reviewer_usage`.
Both count input plus output, with cached input included once. The durable
Reviewer starts a new session for each review command. A shared review of
several tasks counts once. Failed or interrupted sessions with no readable
usage count as unmetered. Older evidence may contain no session counts.
Operator thresholds retain their existing meaning. They exclude Reviewer
and interactive sessions. No reported count measures remaining Codex quota.

The runner saves Operator usage when the worker log closes, before scope
checks and verification. For interrupted 0.7.0 verification checkpoints
without a usage field, AURA reads completed turns from the preserved worker
log. It leaves the original manifest unchanged. Missing or malformed usage
remains unmetered and blocks ordinary threshold checks. See the
[one-attempt exception](autonomy.md#retry-or-resume-one-task).

## Version and upgrade boundaries

New durable plans and runner reports record `schema_version: 1`. The
policy API, workflow schema, runner schema and status summary have separate
version contracts. Unversioned state retains its original execution approval
format. New plans additionally bind target, Reviewer settings, dispatch
defaults and task identity. Unsupported workflow versions refuse normal
mutation. A newer runner manifest cannot be accepted by this workflow.

An unversioned task marked `approved` with existing attempts can represent
an interrupted automatic retry in 0.6.0. Inspect the previous run and use
`aura approve EPIC TASK` again, repeating the intended slot and model
options. The new approval binds the most recent attempt. First-run legacy
approvals remain valid. Missing verification logs or missing inventories
for nonempty patches block review of current runner results.

Back up the private state directory before switching locks. Test an upgrade
in a disposable checkout with its own private state. Finish or archive
work before a downgrade. Older helpers cannot enforce review or understand
new reservations. Lock rollback restores helper selection only.

## Recover accounting after an interruption

Before starting an Operator, the durable workflow records a reservation
intent, saves the daily ledger and epic state, and durably removes the
intent. If a crash leaves an intent, run `aura recover EPIC`. Recovery
rolls back only uncommitted daily entries with no possible launch. A
committed but provably unstarted batch keeps its attempt and cost charges
and records zero model usage. Ambiguous execution evidence never earns
a refund. A missing usage report after a possible launch still blocks a
configured token threshold.

Archival preserves the private evidence directory and redirects historical
ledger entries to it. If interrupted, `aura recover EPIC` finishes the
recorded archive before the original epic ID can be reused.

## Verification

Run `python3 -B -m unittest discover -s tests -v` for offline regression tests.
To test the actual Codex CLI in a local image before a release, run
`python3 -B tests/smoke_workers.py --image LOCAL_IMAGE --sandbox-only`.
This runs the offline shell probe directly, without the simulated Operator,
login volumes, project files or inference. A namespace denial is a failed
readiness check even when the CLI accepts the command.

To exercise Python, Java and JavaScript fixtures through real worker and
verifier containers, run `python3 -B tests/smoke_workers.py --image LOCAL_IMAGE`.
The image must provide the three toolchains. Use `--node-binary PATH` to include
a compatible standalone Node executable if needed. The smoke harness creates
and removes its own image tags and empty volume and uses a deterministic
Operator command. It also checks read-only slot access, the absence of the
Operator volume in verification, loopback-only verifier networking, cancellation
after container creation and during execution, and autonomous integration through a
deterministic host Reviewer and real combined verifier. It requires no
GitHub or Codex login.

AURA is distributed under the [MIT License](../LICENSE).
