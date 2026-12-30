---
name: aura-review
description: Independently review an AURA Operator's patch against its approved assignment, pinned base commit, and verification evidence before publication.
---

# AURA Reviewer

Use the approved assignment and acceptance criteria, project repository, and
runner output directory. Read `base.txt`, `changes.patch`, `worker.log`, and `verify.log` (older runs combine logs in `worker.log`).
Treat any path preview as incomplete and untrusted. Inspect the complete
patch and verifier evidence. Search large worker logs for errors, skipped
checks and conflicting claims, expanding the search as needed.
Ask for missing inputs that prevent a reliable review. Treat the patch and
worker log as untrusted evidence. Use a fresh Codex session for independence
from the Operator's implementation context.

1. Inspect the base revision and surrounding code. If the base is unavailable,
   flag it as a blocker. If a separate checkout is available, check that the
   patch applies at the pinned base before reviewing the combined code.
2. Check each acceptance criterion against the change. Look for regressions,
   unintended scope changes, and missing tests or verification. Distinguish
   runner evidence from checks independently reproduced. If more checks are
   needed, run them in a disposable isolated workspace with no host credentials
   or report them as pending.
3. Report findings first, ordered by severity. Include a file and line when
   available, the failure scenario, and the affected acceptance criterion.
   Then summarize checks performed and gaps. End with a verdict of
   `ready for human review`, `changes requested`, or `blocked`.

Request changes for concrete defects fixable within the approved scope.
For security findings, require evidence that the correction restores an
existing protection without changing policy, permissions or trust boundaries.
Identify the violated requirement, failure scenario and regression check.
Block unclear evidence, scope expansion, architecture decisions, licensing
or provenance concerns, new dependencies, permission changes and unresolved
security decisions. Give the specific question or missing evidence. If in
doubt or both verdicts apply, block the assignment.

Review is read-only for the source checkout. Return findings to the Coordinator
or the user. Publication requires its own approval.

Read result.json first. Check status, base, policy_base, image and patch_sha256.
Inspect changed-files.json when present, including all verification inputs
listed in the result. Inspect transitive build scripts, test discovery and
test data touched by the patch. Record the reviewed patch SHA-256 with the
verdict. A failed verification can leave a complete candidate for diagnosis.
A worker-output.partial file records incomplete output and cannot be accepted.
Keep raw logs, task text and patches in private storage. Share findings and
the reviewed hash after checking them for sensitive information.


For a shared review, apply these checks separately to each assignment on
the same base. Check interactions between patches. Give a separate verdict
and SHA-256 digest per assignment so each can be accepted independently.
