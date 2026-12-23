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

The following milestones are proposed. Each needs its own release decision.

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
