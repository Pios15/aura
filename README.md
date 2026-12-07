# AURA

**Autonomous Unattended Repository Automation** is a Codex plugin for
setting up isolated workers, coordinating approved assignments, and reviewing
their results.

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

## First project

In Codex, ask “Use AURA to set up this repository and smoke-test its worker
with the same verification command our CI uses.” Review and commit the
generated files. From the target checkout, build the image and log in once.

```sh
docker build -t project-aura:local -f .aura/Dockerfile .
docker volume create project-aura-auth
docker run --rm -it --user 1000:1000 --env CODEX_HOME=/codex-home \
  --mount type=volume,source=project-aura-auth,target=/codex-home \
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
  --auth-volume project-aura-auth --task /path/to/assignment.md \
  --output /path/to/new-output
```

The snapshot comes from a committed Git tree. Repositories requiring submodules,
Git LFS content, or Git history during builds need an adapted setup. Review the
patch and logs before publication. Keep the output directory private because logs and diffs can contain project data.

This starter supports manual dispatch of single assignments and independent batches. The Coordinator
workflow is supplied as a skill for an interactive Codex session. See the
[roadmap](ROADMAP.md) for durable scheduling and
review and publication.

## Review an assignment

In a fresh Codex session, invoke `$aura-review` with the approved assignment,
the project checkout, and the runner output directory. The Reviewer checks
the patch against the pinned base, reports findings and verification gaps,
and returns a verdict for human review.

## Turn an epic into issues

Ask the Coordinator to “break issue #42 into assignments and show me the
issue preview.” It uses the bundled `issues.py` helper to render the breakdown
offline. Once you approve creating issues, it uses the host's authenticated
GitHub CLI to create the missing issues and return their URLs. Each issue
references the epic. Use one publisher at a time for an epic. After a partial
failure, retry the same plan. Approval to run the Operators is separate.

Run the offline intake tests with `python3 -m unittest discover -s tests`.

## Run independent assignments in parallel

Select approved tasks whose prerequisites are already in the base commit.
Prepare a separate authenticated volume for each Operator using the login
instructions above. Reserve each volume for this batch until it finishes.

```sh
python3 .aura/parallel.py --repo . --base HEAD --image project-aura:local \
  --jobs 2 --output /tmp/aura-batch-001 \
  --assignment docs.md project-aura-auth-1 \
  --assignment parser.md project-aura-auth-2
```

Each assignment gets its own snapshot, verifier and output directory. A failed
assignment makes the batch exit nonzero. Other assignments finish normally.
Review successful patches and run project checks on the combined changes
before dispatching the next wave. Cross-batch claims remain manual.
