#!/usr/bin/env python3
"""Compare coordination work for the same final Git tree. No accounts required."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_runner import Fixture
from runtime import digest

TASKS = (
    ("vocabulary", "Add offline vocabulary"),
    ("selection", "Add candidate selection"),
    ("editor", "Wire editor to vocabulary and selection"),
)
OPERATOR = r"""#!/bin/sh
set -eu
read -r title
cat >/dev/null
case "$title" in
    Add\ offline*|Build*) echo vocabulary > vocabulary.txt;;
esac
case "$title" in
    Add\ candidate*|Build*) echo selection > selection.txt;;
esac
case "$title" in
    Wire*|Build*) cat vocabulary.txt selection.txt > editor.txt;;
esac
"""
VERIFY = """#!/bin/sh
set -eu
if test -f vocabulary.txt; then grep -qx vocabulary vocabulary.txt; fi
if test -f selection.txt; then grep -qx selection selection.txt; fi
if test -f editor.txt; then
    test -f selection.txt
    test -f vocabulary.txt
    printf 'vocabulary\\nselection\\n' | cmp - editor.txt
fi
echo verified
"""


def assignment(key, title, depends=()):
    return dict(id=key, title=title, scope="Produce the specified fixture files",
                acceptance="Match the expected contents", verification="Run the fixture verifier",
                depends_on=list(depends))


def run_case(strategy):
    case = Fixture()
    case.setUp()
    try:
        # Only synthetic Git objects and deterministic tools enter this checkout.
        (case.repo / ".aura/verify.sh").write_text(VERIFY)
        subprocess.run(["git", "commit", "-qam", "fixture verifier"], cwd=case.repo,
                       env=case.env, check=True)
        subprocess.run(["git", "branch", "-M", "main"], cwd=case.repo, env=case.env, check=True)
        case.tool("codex", OPERATOR)
        if strategy in ("single", "do"):
            tasks = [assignment("all", "Build all three outputs")]
        else:
            tasks = [assignment(*item) for item in TASKS[:2]]
            tasks.append(assignment(*TASKS[2], depends=("vocabulary", "selection")))
        if strategy == "local-batch":
            for task in tasks:
                task["allowed_files"] = [task["id"] + ".txt"]
        plan = case.root / "plan.json"
        plan.write_text(json.dumps(tasks))

        commands = 0

        def flow(*args):
            nonlocal commands
            commands += 1
            result = case.cli("workflow.py", "--github", "fixture/sample", "--epic", "1", *args)
            if result.returncode:
                raise RuntimeError(f"Fixture {strategy} failed at {args[0]} {result.stderr}")
            return result.stdout.strip()

        start = time.monotonic()
        root = case.root / "state/aura" / digest(b"workflow:fixture/sample:1")
        if strategy not in ("local-batch", "do"):
            flow("plan", "--image", "fixture", "--target", "main", "--plan", plan)
            for index, task in enumerate(tasks):
                flow("approve", task["id"], "--volume", f"fixture-{index}")

        def state():
            return json.loads((root / "state.json").read_bytes())

        boundary = ["--target", "main", "--hours", "0.1",
                    "--allow", "vocabulary.txt", "--allow", "selection.txt", "--allow", "editor.txt"]
        if strategy == "do":
            flow("do", "--objective", tasks[0]["scope"], "--title", tasks[0]["title"],
                 "--image", "fixture", "--volume", "fixture-1", *boundary)
        elif strategy == "shared":
            for wave in (("vocabulary", "selection"), ("editor",)):
                flow("dispatch", "--jobs", "2")
                flow("review", *wave)
                for key in wave:
                    approval = state()["tasks"][key]["review"]["candidate"]["patch_sha256"]
                    flow("accept", key, "--patch-sha256", approval)
        else:
            options = []
            if strategy in ("auto-shared", "local-batch"):
                options.extend(["--jobs", "2", "--shared-review"])
            if strategy == "local-batch":
                options.extend(["--plan", plan, "--image", "fixture", "--volume-prefix", "fixture-"])
            flow("auto", *options, *boundary)
        elapsed = time.monotonic() - start
        final = state()

        def git(*args):
            return subprocess.check_output(["git", "-C", root / "objects.git", *args], env=case.env)

        if git("show", final["head"] + ":editor.txt") != b"vocabulary\nselection\n":
            raise RuntimeError("Bad final fixture contents")
        runs = [root / name for task in final["tasks"].values() for name in task["runs"]]
        combined = [root / task["combined_check"] for task in final["tasks"].values()]
        for check in [*runs, *combined]:
            if (check / "verify.log").read_text().strip() != "verified":
                raise RuntimeError("Missing verification evidence")
        if "publication" in final or any(t["state"] != "integrated" for t in final["tasks"].values()):
            raise RuntimeError("Unexpected final state")
        return dict(strategy=strategy, commands=commands, operators=len(runs), reviews=len(final["review_sessions"]),
                    verifications=len(runs) + len(combined),
                    assignment_bytes=sum((run / "assignment.md").stat().st_size for run in runs),
                    tree=git("rev-parse", final["head"] + "^{tree}").decode().strip()), elapsed
    finally:
        case.doCleanups()


def compare(repeat):
    rows = []
    trees = set()
    for strategy in ("do", "single", "serial", "shared", "auto-shared", "local-batch"):
        samples = []
        first = None
        for _ in range(repeat):
            row, elapsed = run_case(strategy)
            if first and first != row:
                raise RuntimeError("Nondeterministic fixture result")
            first = row
            samples.append(elapsed)
            trees.add(row["tree"])
        rows.append(dict(first, median_seconds=round(statistics.median(samples), 3)))
    if len(trees) != 1:
        raise RuntimeError("Strategies produced different Git trees")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("Choose at least one repetition")
    print(json.dumps(compare(args.repeat), indent=2))
