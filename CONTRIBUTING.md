# Contributing to AURA

Use Python 3.9-compatible syntax and the standard library for runtime code.
Run the offline suite from the repository root.

```sh
python3 -B -m unittest discover -s tests -v
git diff --check
```

Tests use temporary Git repositories and deterministic Docker, Codex and
GitHub doubles. Do not supply real credentials. The [offline comparison](benchmarks/README.md)
checks how different plans affect coordination work. Changes to containers
should also pass the [rootless smoke suite](docs/guide.md#verification)
on a controlled host with a trusted image. Keep authenticated trials separate
from untrusted pull request builds.

## Compatibility

- The launcher loads flat Python files from a locked commit. A working tree
  edit is visible to direct tests. Use a disposable checkout and fresh lock
  for launcher tests. Never update a consumer's lock as a side effect of a test.
- Preserve policy API 1 entry points, hook ordering and legacy approval
  hashes. Add a fixture for each new persistent format. Retain the original
  [historical fixtures](tests/fixtures/README.md).
- Changes to scheduling, review or publication need a failure case and a
  restart case. Assert actual invocation counts, evidence and remote writes.
  Include checks for interrupted or missing results.
- Keep provider-specific commands and telemetry in the provider implementation.
  Keep authorization decisions in the engine. A missing provider capability
  must leave work in a safe, inspectable state.

## Pull requests

Explain the observed behavior, expected result and compatibility implications.
Report checks performed, skipped checks and remaining risks. Avoid including
private assignments, patches, transcripts or credentials in reports.
Use [private reporting](SECURITY.md) for security issues.
