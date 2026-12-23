# Historical execution approvals

These are synthetic local workflows created using the original Git blobs
from 0.5.0 (`eaea917`) and 0.6.0 (`60462fc`). The 0.6.0 case uses
`--simple`. Both ran the matching `workflow.py plan` and `approve` in
the deterministic Git and Docker fixture from `tests/test_runner.py`.
Only timestamps and local UIDs were normalized. No real project evidence
or credentials are included.

The compatibility tests restore each original JSON file alongside a fresh
copy of the same Git objects and exercise dispatch, review and acceptance
with the working tree's helpers. Preserve these files when introducing new
versions. Never recompute the expected approval from the code under test.
