# AURA

AURA coordinates AI coding work in isolated containers. Give it a scoped
assignment and it produces a patch, runs the project's verifier, requests
an independent review and checks the combined commit. You control merges.

AURA uses Python, Git, local rootless Docker on Linux and Codex. GitHub
publication uses the host's Git credentials and GitHub CLI. Distributed
under the [MIT license](LICENSE).

See [release notes and upgrade guidance](CHANGELOG.md) for existing projects.

## Start here

From a trusted Git checkout of AURA, put the launcher on your PATH.

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/aura" ~/.local/bin/aura
```

Follow the [setup guide](docs/guide.md#short-commands) to configure the
target repository, commit its verifier, build a trusted image and set up
a dedicated Operator login volume. Then run from the project root.

```sh
aura install
aura verify
aura doctor --full
```

The launcher runs helpers from the Git commit in `.aura/aura.lock`.
Uncommitted helper edits do not affect a locked installation. Review the
lock and any host adapter before use. The [full check](docs/guide.md#check-local-readiness)
starts a disposable container and checks for local logins. Confirm model
access and available quota separately before leaving a job unattended.

## Run one objective

Experimental on the default policy. List the exact repository-relative
files that may change. AURA prints a local epic number. The example keeps all
commits private and runs from the committed local target branch.

```sh
aura do "Document the parser's empty input behavior" \
  --profile standard --allow docs/parser.md --simple
aura list
```

Use `--preview` first to inspect the [45-minute profile](docs/autonomy.md#execution-profiles) and permissions.
To explicitly authorize pushing a feature branch and opening a draft PR,
add `--draft`. AURA never merges. Read the [authorization and recovery
guide](docs/autonomy.md) before granting unattended access.
Use [`aura background`](docs/autonomy.md#keep-working-after-closing-a-terminal)
to let a job continue after you close the terminal.

For an existing GitHub issue, [plan it directly](docs/guide.md#run-one-github-issue)
with `aura plan 42 --single-issue`. If work stops, [retry or resume one task](docs/autonomy.md#retry-or-resume-one-task)
after checking `aura status 42`.

## Coordinate an epic

For a reviewed local batch, [start the whole plan in one command](docs/autonomy.md#start-a-local-batch)
with `aura auto --plan FILE --hours 4 --allow PATH`. Add one `--allow` per file.

For a reviewed plan and a GitHub epic, the guided workflow keeps issue
creation, execution, acceptance and publication separate.

```sh
aura preview 43
aura create-issues 43
aura plan 43
aura approve 43 parser
aura run 43
aura review 43 parser
aura accept 43 parser
aura publish 43
```

Repeat approval and review for each task. The workflow requires a recorded
favorable review of the exact candidate before integration or publication.

## Learn more

- [Installation, plans and command reference](docs/guide.md)
- [Unattended work, boundaries and recovery](docs/autonomy.md)
- [Trust and credentials](docs/guide.md#requirements-and-trust)
- [Project policies](docs/guide.md#trusted-project-policies-api-v1)
- [Offline benchmark](benchmarks/README.md)
- [Roadmap and release criteria](ROADMAP.md)
- [Contributing](CONTRIBUTING.md)
- [Security reporting](SECURITY.md)

Run offline tests in a Git clone with `python3 -B -m unittest discover -s tests -v`.
See [container smoke tests](docs/guide.md#verification) for the separate
rootless Docker harness.
