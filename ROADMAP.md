# AURA roadmap

The goal is a reviewable change from a bounded objective. For routine work
the owner authorizes the scope once and reviews the resulting PR. AURA stops
for an unresolved design, security, licensing or verification decision.
Merges stay with the owner.

This is a proposed release sequence. Development builds currently retain the
0.6.0 package version. Use the commit printed by `aura verify` to identify
the helpers in use. Experimental features on this branch span several
milestones. Each milestone below needs its own release decision.

## Corrective release for 0.6.x

The original 0.6.0 workflow at `60462fc` could accept a verified patch
without recording independent review. Verifier exits 75 and 125 could also
cause a repeated Operator call. Prioritize a small backport for consumers
that cannot adopt the whole development branch.

- Require a recorded favorable verdict bound to the exact candidate before
  acceptance and publication. Document fresh review of historical work.
- Separate a confirmed pre-launch failure from an ambiguous process exit.
  Preserve the failed candidate and never relaunch on verifier failure.
- Validate a lost PR response against the intended repository, head, target
  and mode. Never overwrite an existing branch.
- Exercise the backport with historical approvals, a project adapter and a
  locked upgrade and rollback. Publish migration notes before tagging.

## 0.7.0 — foundations

The branch includes versioned state and result readers, historical approval
fixtures, recoverable reservations, a Codex provider module, a shorter README
and a [setup guide](docs/guide.md).

1. Run clean installs and [rootless container tests](docs/guide.md#verification)
   on supported hosts. Include interrupted Docker startup and cancellation.
2. Extend the Git ref interruption regression to storage failures.
   Demonstrate that recovery cannot advance a dependency or spend a second
   reservation without evidence.
3. Preserve the flat helper layout and policy API while separating orchestration
   from CLI input. Keep decision logic testable without subprocesses.
4. Document the adapter trust boundary, including imports and local account
   state. Validate upgrades against a consumer pinned to the previous release.

## 0.8.0 — bounded autonomy

[Experimental commands](docs/autonomy.md) cover one objective, local batches,
parallel Operators, independent reviews, cancellation, recovery, cost
thresholds and optional draft PRs.

1. Trial a low-risk local assignment with a real provider and dedicated account.
   Test expired credentials, unsupported models, missing usage and cancellation.
2. Exercise publication in a disposable repository with restricted credentials.
   Simulate a moved target, lost response and competing branch creation.
3. Trial the [adapter opt-in](docs/guide.md#adapter-autonomy-api-1) with a real consumer. Preserve its
   issue validation, file restrictions, verifier and publication vetoes.
   Keep adapters in guided mode until they pass the same contract tests.
4. Validate [offline verification](docs/guide.md#offline-verification) with
   real builds and document Operator credential and network profiles. Exact
   file limits constrain the candidate patch. They cannot establish semantic
   safety or prevent all effects of a permitted code change.

## 0.9.0 — usability and evaluation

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
