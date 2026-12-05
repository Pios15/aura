# AURA

**Autonomous Unattended Repository Automation** is a Codex skill and a starter
runner for isolated development assignments. Install the `aura/` folder as a
Codex skill (for example, in `~/.codex/skills/aura`), then ask Codex to use
`$aura` to set up the current repository. The skill uses the repository's build
and CI configuration to generate its worker image and verification command.

The Coordinator plans and delegates. The Python runner executes one approved
assignment in rootless Docker. The Operator is Codex inside that container.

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

This starter supports manually dispatched, serial assignments. Durable task
claims, parallel scheduling, GitHub issue creation, and publication are future
work. The Coordinator workflow is supplied as a skill for an interactive Codex
session.
