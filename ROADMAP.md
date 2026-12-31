# AURA roadmap

The goal is a reviewable change from a bounded objective. For routine work
the owner authorizes the scope once and reviews the resulting PR. AURA stops
for an unresolved design, security, licensing or verification decision.
Merges stay with the owner.

## 0.7.0 — foundations

[Release notes and upgrade guidance](CHANGELOG.md) cover the review and
retry fixes for 0.6.0, historical approvals, local state recovery and
experimental unattended execution. Use the commit printed by `aura verify`
to identify the exact helpers in use.

The [offline suite](CONTRIBUTING.md) covers interrupted reservations,
storage failure between integration and state persistence, and legacy
upgrades. The [rootless Docker harness](docs/guide.md#verification)
also exercises cancellation at startup and during execution.

## 0.7.1 — recovery validated in rePhone

In Trial 2, the host process stopped during verification on 0.7.0. Version
0.7.1 [reverified the original patch](docs/guide.md#recover-an-interrupted-verification),
preserved the interrupted evidence and recovered the Operator usage. One
independent review and combined verification led to [draft PR #52](https://github.com/Pios15/rePhone/pull/52).
GitHub CI passed. There was one renewed authorization and no implementation retry.

| Trial 2 | Sessions | Reported tokens | Cached input included |
| --- | ---: | ---: | ---: |
| Operator | 1 | 215,019 | 187,731 |
| Reviewer | 1 | 240,573 | 193,374 |
| Total | 2 | 455,592 | 381,105 |

Review used more reported tokens than implementation in both trials. In
Trial 2 it took 48 seconds. Combined verification took about 271 seconds
of the 333-second continuation. Measure token use and elapsed time separately.
Reported tokens cannot establish subscription usage or cost.

The following milestones are proposed. Each needs its own release decision.

## 0.8.0 — recover routine work safely

A developer should be able to identify a stop, repair its cause and continue
the approved work without editing evidence, rebuilding the plan or repeating
a completed stage. Use these three consumer cases as regression scenarios.

| Trial | Observed stop | Expected recovery |
| --- | --- | --- |
| Numpad Star | Operator exhausted the session threshold before review | Authorize review of the verified candidate without another Operator |
| Numeric entry | Host process disappeared during verification | Preserve the 0.7.1 verifier-only recovery path and original evidence |
| Multilingual T9 | Operator received HTTP 401, produced no patch and reported no usage | Identify the affected login, guide renewal and explain what authority is needed for another attempt |

### Delivery order and acceptance criteria

1. **Authentication diagnostics and guided renewal.** Reproduce the missed
   T9 authentication hint with sanitized provider events. Distinguish the
   Operator slot from the host Reviewer and separate login failures from
   model access, rate limits and quota. Guide renewal of only the affected
   login, then repeat the [local preflight](docs/guide.md#short-commands).
   Explain that local login status cannot guarantee provider acceptance.
   Keep credentials and raw diagnostics private. Never switch accounts or
   launch a paid probe automatically.
2. **Safe recovery of unmetered attempts.** T9 recorded a started turn and
   a failure. No patch and no usage report do not prove zero consumption.
   Preserve the attempt, original grant and unknown usage. Count zero only
   for a proven non-launch or valid zero report. Keep automatic retries
   blocked on ambiguous execution. Define an explicit, audited path for
   one fresh attempt when project policy permits uncertainty. Show which
   session, epic and daily limits apply. A new session alone cannot clear
   an epic or daily block. If a limit cannot be honored, explain the block.
3. **Explicit retry and continuation.** Distinguish a new Operator attempt,
   [verifier-only recovery](docs/guide.md#recover-an-interrupted-verification)
   and review-only continuation. Preview the exact task, approval, files,
   models, budgets and publication rights before authorization. Revalidate
   the issue, base, policy and applicable evidence. A review-only grant
   cannot dispatch work or corrections. Repeating a recovery request after
   a restart must not duplicate a provider call or publish twice.
4. **Actionable monitoring.** Give CLI and JSON consumers the failed stage,
   affected role or slot, reason, evidence available, active limit and next
   safe action. Distinguish pending, unavailable and reported zero usage.
   Show when credentials have been repaired but a budget still blocks retry.
5. **Cumulative accounting.** Show known totals and unknown attempts across
   grants by role, including cached input and repeated work. Preserve existing
   Operator-only limits. A Trial 2 replay must show 455,592 combined tokens
   and 44,408 remaining against the original 500,000 allowance. In Trial 1,
   a review admitted under a 50,000-token threshold reported 165,382 tokens.
   Explain that [pre-call checks](docs/autonomy.md#limit-provider-calls-by-reported-usage)
   cannot cap in-flight consumption. Never show an exact remaining balance
   when usage is unknown.
6. **Single-issue execution.** Accept one approved GitHub issue without
   requiring an artificial parent and child. Reuse scoped approval, issue
   revision checks, adapter vetoes, independent review, combined verification
   and optional draft publication. Measure preparation time and interventions
   through a CI-passing draft. Merging stays with the owner.

Replay all three scenarios with deterministic fixtures. Assert provider call
counts, preserved evidence, usage and authorization boundaries, including
denied retries and stale approvals. Keep the fixtures free of consumer data.

### Remaining release checks

- Exercise expired credentials, unsupported models and cancellation with a
  dedicated account. Simulate a moved target, lost publication response and
  competing branch creation in a disposable repository.
- Preserve [adapter policy checks](docs/guide.md#adapter-autonomy-api-1) for
  issues, files, verification and publication. Keep other adapters in guided
  mode until they pass the contract tests.
- Validate [offline verification](docs/guide.md#offline-verification) with real
  builds. Tell Operators which Git, network and build operations are available
  and which checks the independent verifier owns.

### Deferred until routine recovery works

Revisit role reservations, more parallel scheduling and the following
experiments after the six outcomes above are validated.

- **Reduce Reviewer context without losing findings.** Measure tool calls,
   repeated reads, cached and uncached input, output and elapsed time by role.
   Compare current review with a concise evidence index on the same patches
   and model settings. Retain access to all original evidence and independent
   inspection. Require fewer reported tokens on matched runs with no loss of
   seeded defect detection, including changed tests and inconsistent receipts.
- **Test execution resilience independently of recovery.** Trial 2 resumed
   under a temporary host service. The original termination cause is unknown.
   Interrupt the terminal, coordinator and runner separately during verification.
   Check lease ownership, cancellation, deadlines, orphan cleanup and restart.
   Require a durable result or an actionable recovery path with no duplicate
   Operator or inferred success. Use these tests to decide whether AURA needs
   a supervisor or documented host service integration.
- **Reduce verification time while preserving isolation.** Time candidate,
   recheck and combined verification separately. Benchmark cold builds against
   a trusted, immutable dependency seed with private writable storage per run.
   Compare identical commits, images and checks. Test stale inputs and cache
   contamination before generalizing beyond the consumer. Keep fresh independent
   verification and verification of the exact integrated commit mandatory.

## 0.8.2 — nested sandbox field trial

The greenfield consumer reported a successful live run on RC5
(`7f41f86fecea`). The filtered Operator sandbox started, verification stayed
isolated and the Reviewer challenged the submitted work. The documentation
assignment used 605,608 reported tokens, mostly cached input. The report
doesn't split usage by role or establish a change in review efficiency.

An independent Codex review of the [nested-v1 filter](docs/sandbox.md)
and activation path on RC5 supported experimental opt-in use. Follow-up
checks exercise inner network and filesystem isolation and repeat readiness
before a retry. The consumer's assignment review covered a different patch.

## 0.9.0 — usability and evaluation

### First follow-ups from RC5

1. **Make usage interpretable before adding budget modes.** Show reported
   input, cached and uncached input, output and total by role and across
   attempts. Test a missing cache count, an explicit zero and a count
   greater than input. Mark an unreliable breakdown as unknown while
   retaining valid totals. Preserve existing grant limits. Compare matched
   tasks before assigning any economic weight to cached input.
2. **Guide focused checks.** The Operator encountered missing dependencies
   and browser sandbox restrictions while independent verification passed.
   For documentation changes, suggest relevant checks such as links and
   formatting. Explain which tools are confirmed available in the worker
   and which checks run in the verifier. On a missing prerequisite or
   sandbox denial, report the limitation and avoid retrying unchanged or
   weakening isolation. Measure redundant probes and missed defects on
   the same task. Keep independent verification mandatory.

### Authorize an outcome in everyday terms

The first greenfield consumer used the standard CLI and offline verification.
The first Operator reported 602,825 tokens in one turn, including 571,587
cached input. Verification passed in 16 seconds, but the 500,000-token
threshold stopped review. Account usage rose six percentage points between
samples while the Coordinator was active. The first sample was already
13,678 tokens into execution. These data cannot establish a conversion rate.

A one-attempt policy prevented native patch reuse for a correction. The
consumer supplied the patch to a separate scoped plan. The correction and
review reported 869,074 tokens and reached a verified draft. The reported
feature total across plans was 1,818,032. A single grant or plan therefore
understates the work required for delivery.

1. **Make token entry optional throughout recovery.** Let owners set a
   reusable project policy in minutes, tasks, allowed corrections, review
   rounds and draft rights. Preview the maximum number of role executions
   before launch. Apply the same policy to retry and resume. Preserve explicit
   token limits and stricter adapter rules. A role execution may involve
   many provider requests. Show uncertainty when capacity is unknown.
2. **Keep corrections on the original task.** Detect incompatible limits
   before launch. One implementation plus one authorized correction needs
   two Operator attempts and room for two independent reviews. Respect a
   hard one-attempt ceiling. Provide an explicit amendment where policy
   allows it, preserving the original approval, evidence, scope and spend.
   Never start a new plan automatically to reset a limit.
3. **Share evidence between sequential workers.** Provide a small read-only
   index of relevant paths, symbols, pinned tool versions, environment
   capabilities, patch digests and failing test locations. Prefer references
   over copying logs into prompts. Bind entries to the relevant source tree,
   candidate, image and policy. Discard stale entries. Treat agent notes as
   untrusted leads. Keep credentials, private transcripts and writable
   workspaces separate. Reviewers inspect the diff independently and retain
   access to original evidence. Reverify each changed candidate and the
   exact integrated commit.
4. **Separate workload, estimates and account observations.** Report input,
   cached input, output and reasoning subsets without double counting. Keep
   provider-specific estimates optional and label their assumptions. When
   available, retain only allowance readings, window identifiers and times.
   Mark missing readings, resets and concurrent activity. Keep observed
   account movement separate from attributable usage.

Replay the greenfield case with a synthetic fixture. Compare runs with and
without the evidence index. Measure human interventions, repeated discovery,
time to a reviewed draft, role usage and missed defects. Include misleading
notes, stale paths and a previously passing test that now fails. Require
independent detection before adopting the optimization. Count repeated
checks that uncover defects separately from redundant exploration.

### Broader evaluation

The [offline comparison](benchmarks/README.md) measures coordination work
and checks final tree equality. Use it to catch extra calls and lost gates.

- Compare a direct agent, one AURA objective and a split plan against the same
  acceptance criteria. Report human interventions, repeat attempts, cached
  input, review effort, elapsed time, verified outcomes and missed defects.
- Include seeded defects, overlapping edits, altered test inputs and interrupted
  runs. Publish the corpus and aggregate results without private assignments.
- Evaluate a real adapter consumer and a second independent project. Recruit a
  new contributor to install AURA, diagnose a failed run and verify a PR from
  its evidence without author assistance.

## 1.0.0 — stability decision

Publish a supported platform matrix, CLI and evidence schemas, provider and
policy compatibility rules, release checks, migration window, recovery drills
and [security reporting process](SECURITY.md). Require reproducible installs
from a release tag and documented results from both consumer trials.

Keep the engine MIT-licensed and usable independently of any marketplace.
Add a second provider only against a real integration need and the same
review, isolation, cancellation and accounting tests.
