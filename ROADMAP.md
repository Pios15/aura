# AURA development status

The Coordinator and Reviewer skills support project setup, bounded plans,
evidence-based review and explicit publication approval. The Python helpers
implement offline intake, issue creation and native links, pinned worker and
verification containers, bounded parallel batches, and a durable epic workflow.

The durable workflow records plan, execution, review and publication decisions.
It schedules ready assignments in waves, detects stale issue revisions, retains
attempts, and requires verified combined commits before releasing dependent work.
The [guide](docs/guide.md) covers interruption recovery and PR publication.

The experimental [unattended workflow](docs/autonomy.md) defaults to one
Operator and supports explicit parallel waves under the default policy. It requires a fresh recorded review
before integration and can publish a draft PR under an explicit grant.
Before a stable release, validate container cleanup, live provider behavior,
interrupted publication and custom policy support on independent projects.

Offline regressions exercise intake, duplicate dispatch, failed verification,
dependency release, changed issue revisions and publication reconciliation.
The rootless Docker harness exercises Java, Python and JavaScript fixtures.

## Further evaluation

Evaluate Coordinator decomposition and independent Reviewer findings on the
same real epic over time. Compare acceptance-criterion coverage and detection
of seeded regressions. Real authenticated Codex and GitHub runs require an
authorized project and account. Deployment across multiple machines would
require a shared transactional coordinator and separate credential policy.
