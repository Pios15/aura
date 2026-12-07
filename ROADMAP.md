# AURA roadmap

Today, the Codex plugin supports interactive planning and independent review, and its runner executes one approved assignment in rootless Docker. The milestones below describe future work.

## 1. Coordinator and GitHub intake

Available now: offline plan preview and serial creation of GitHub issues with epic references, stable assignment IDs and retry reconciliation. Native sub-issue links and automated execution intake are pending.

- Give the Coordinator an epic or a GitHub issue. Have it propose child assignments with acceptance criteria, dependencies, and verification commands.
- Use a host-side GitHub adapter to create and link child issues after plan approval. Record stable assignment IDs and reconcile existing issues before retrying so a partial failure does not create duplicates.
- Fetch eligible issues and verify execution approval against the current issue revision before dispatch. Keep GitHub credentials on the host. Track plan approval, execution approval, and publication approval separately.

## 2. Durable scheduling and parallel Operators

Available now: bounded, explicitly dispatched batches of independent tasks with a shared pinned base and separate per-task volumes and results.

- Store task state and dependency information. Claim work atomically, recover interrupted runs, and retry transient failures within configured limits.
- Dispatch independent tasks with a concurrency limit. Give each run its own workspace, artifacts, and writable state. Define a safe sharing policy for authentication and dependency caches before enabling concurrency.
- Record the base commit and result for each assignment. Start dependent tasks from a base that includes their prerequisites. Surface overlapping changes and verify the combined result against the epic's acceptance criteria.

## 3. Review and publication

- Verify each patch against its pinned base and run project checks. Integrate the Reviewer skill into the Coordinator's handoff with the issue, diff, and verification evidence.
- After publication approval, use the host-side adapter to publish a feature branch and open a PR against the project's configured target branch. Record the PR on the assignment and leave merge approval to the repository's existing review process.

## 4. Portable setup and evaluation

- Exercise setup on Java, Python, and JavaScript sample projects. Validate toolchain selection, dependency installation, and CI-equivalent verification on real worker runs.
- Add repeatable scenarios for epic decomposition, failed verification, duplicate dispatch, and dependent changes. Use these to evaluate changes to Coordinator and Reviewer instructions.

## Ideas from Everything Claude Code

The linked [WorldFlowAI toolkit](https://github.com/WorldFlowAI/everything-claude-code#whats-inside) includes Planner and Code Reviewer roles, verification loops, and an evaluation harness. The first experiment would adapt the Planner and Reviewer instructions to AURA's assignment and review formats and evaluate them on the same epic. Compare the resulting plans for clear acceptance criteria and correct dependencies, then check whether the Reviewer catches a seeded regression using the patch and test evidence.

AURA uses Codex for the Coordinator, Operator, and any separate Reviewer.
Adapt selected role instructions into Codex-compatible prompts or skills,
using the existing Coordinator for planning and the Operator for implementation.
Add a separate Reviewer when an independent assessment of the diff and
verification evidence is useful. Treat verification commands as part of the
runner's workflow. Consider further roles only if evaluation shows a recurring
gap that a separate assignment would address.
