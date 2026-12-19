import json
from test_runner import Fixture


class WorkflowTests(Fixture):
    def flow(self, *args, ok=True):
        r = self.cli("workflow.py", "--github", "owner/project", "--epic", "8", *args)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0)
        return r.stdout.strip()

    def status(self):
        return json.loads(self.flow("status"))

    def test_dependency_review_integration_and_publication_gate(self):
        task = dict(id="first", title="Add result", scope="Add fixture",
                    acceptance="Checks pass", verification="Run verifier")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([task, dict(task, id="second", depends_on=["first"])]))
        from pathlib import Path
        root = Path(self.flow("plan", "--repo", self.repo, "--plan", plan, "--image", "fixture",
                             "--target", "main", "--reasoning-effort", "high"))
        for key in ("first", "second"):
            self.flow("approve", key, "--volume", key + "-volume")
        self.flow("dispatch")
        state = self.status()
        self.assertEqual(state["tasks"]["first"]["state"], "review")
        self.assertEqual(state["worker"]["reasoning_effort"], "high")
        self.assertEqual(state["tasks"]["second"]["state"], "approved")
        self.flow("publish", "--approved-head", state["head"], ok=False)
        self.flow("accept", "first", "--patch-sha256", "wrong", ok=False)
        for key in ("first", "second"):
            if key == "second":
                self.flow("dispatch")
            task = self.status()["tasks"][key]
            result = json.loads((root / task["runs"][-1] / "result.json").read_text())
            self.flow("accept", key, "--patch-sha256", result["patch_sha256"])
        state = self.status()
        self.assertEqual(state["tasks"]["second"]["run_base"], state["tasks"]["first"]["commit"])
        self.assertEqual(state["tasks"]["second"]["commit"], state["head"])
        self.assertFalse((self.repo / "result").exists())

    def test_revision_and_publication_recovery(self):
        from unittest.mock import patch
        from workflow import current, publish
        from pathlib import Path
        task = dict(title="Task", body="body", state="integrated", issue=4, revision="stale")
        head = "b" * 40
        state = dict(github="owner/project", epic=8, base="a" * 40, head=head,
                     target="main", tasks={"a": task})
        issue = dict(id=14, updated_at="today", title="Task", body="body", state="open")
        with patch("workflow.github", return_value=issue), self.assertRaises(ValueError):
            current(task, state)
        task["issue"] = None
        pr = dict(html_url="https://example.invalid/pr/1", head={"sha":head}, state="open")
        with patch("workflow.git", return_value=b"other refs/heads/main"), self.assertRaises(ValueError):
            publish(self.root, state, head)
        with patch("workflow.git", return_value=(state["base"] + " refs/heads/main").encode()), \
                patch("workflow.github", return_value=[pr]) as api:
            publish(self.root, state, head)
            publish(self.root, state, head)
            self.assertEqual(api.call_count, 1)
            self.assertEqual(task["pr"], pr["html_url"])

    def test_conflicting_changes_leave_verified_head_intact(self):
        from pathlib import Path
        task = dict(id="one", title="one", scope="demo", acceptance="demo", verification="demo")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([task, dict(task, id="two", title="two")]))
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        self.tool("codex", "#!/bin/sh\nhead -1 > result\n")
        for key in ("one", "two"):
            self.flow("approve", key, "--volume", key + "-vol")
        self.flow("dispatch", "--jobs", "2")
        for key in ("one", "two"):
            task = self.status()["tasks"][key]
            result = json.loads((root / task["runs"][0] / "result.json").read_text())
            self.flow("accept", key, "--patch-sha256", result["patch_sha256"], ok=(key == "one"))
        state = self.status()
        self.assertEqual(state["head"], state["tasks"]["one"]["commit"])
        self.assertEqual(state["tasks"]["two"]["state"], "review")

    def test_retry_and_completed_run_recovery(self):
        from pathlib import Path
        from test_runner import DOCKER
        task = dict(id="fixture", title="demo", scope="demo", acceptance="demo", verification="demo")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([task]))
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        self.tool("docker", DOCKER.replace("    run)", '''    run)
        if [ ! -f "$HOME/once" ]; then touch "$HOME/once"; exit 125; fi'''))
        self.flow("approve", "fixture", "--volume", "my-volume")
        self.flow("dispatch", "--retries", "1")
        state = self.status()
        task = state["tasks"]["fixture"]
        self.assertEqual(len(task["runs"]), 2)
        self.assertEqual(task["state"], "review")
        task["state"] = "running"
        (root / "state.json").write_text(json.dumps(state))
        self.flow("dispatch")
        recovered = self.status()["tasks"]["fixture"]
        self.assertEqual(recovered["state"], "review")
        self.assertEqual(recovered["runs"], task["runs"])

    def efficiency_plan(self, *flags, ok=True):
        from pathlib import Path
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([dict(id="docs", title="docs", scope="demo",
                                         acceptance="demo", verification="demo")]))
        (self.repo / ".aura/config.json").write_text(json.dumps({
            "simple_operator": {"model": "small"}, "limits": {"tokens_per_epic": 100}}))
        self.tool("codex", """#!/bin/sh
set -eu
cat > "$HOME/prompt"
if test -f ../previous.patch; then
    git apply ../previous.patch
    echo revised >> result
else
    echo original > result
fi
echo '{"type":"turn.completed","usage":{"input_tokens":10,"cached_input_tokens":7,"output_tokens":2}}'
""")
        return Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main",
                              *flags, ok=ok))

    def test_epic_threshold_and_retry_usage(self):
        for limit in ("0", "-1", "101"):
            self.efficiency_plan("--tokens", limit, ok=False)
        self.efficiency_plan("--tokens", "12")
        self.flow("approve", "docs", "--volume", "test")
        self.flow("dispatch")
        self.flow("reject", "docs", "--reason", "fix")
        output = self.flow("approve", "docs", "--volume", "test", ok=False)
        self.assertIn("12 tokens (7 cached input)", output)
        self.assertIn("0 remaining", output)
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "rejected")

    def test_reuse_and_pinned_model_through_integration(self):
        root = self.efficiency_plan()
        approve = ("approve", "docs", "--volume", "test", "--simple")
        self.flow(*approve, "--reuse", ok=False)
        self.flow(*approve)
        self.flow("dispatch")
        self.flow("reject", "docs", "--reason", "fix")
        self.flow(*approve, "--reuse")
        self.flow("dispatch")
        task = self.status()["tasks"]["docs"]
        run = root / task["runs"][-1]
        report = json.loads((run / "result.json").read_text())
        self.assertEqual(report["requested_worker"], dict(model="small", reasoning_effort="low"))
        self.assertEqual(report["reference_sha256"], task["reuse"]["sha256"])
        self.assertIn("fix", (self.root / "prompt").read_text())
        self.assertIn("+original\n+revised", (run / "changes.patch").read_text())
        self.flow("accept", "docs", "--patch-sha256", report["patch_sha256"])
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "integrated")

    def test_changed_reference_never_reaches_operator(self):
        root = self.efficiency_plan()
        approve = ("approve", "docs", "--volume", "test")
        self.flow(*approve)
        self.flow("dispatch")
        self.flow("reject", "docs", "--reason", "fix")
        self.flow(*approve, "--reuse")
        first = self.status()["tasks"]["docs"]["runs"][0]
        (root / first / "changes.patch").write_text("replacement")
        self.flow("dispatch", ok=False)
        self.assertNotIn("previous.patch", (self.root / "prompt").read_text())
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "failed")

    def test_interactive_retry_shows_usage_before_declining(self):
        import subprocess
        import sys
        from test_runner import SRC
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("dispatch")
        self.flow("reject", "docs", "--reason", "fix")
        result = subprocess.run(
            [sys.executable, "-B", SRC / "workflow.py", "--github", "owner/project",
             "--epic", "8", "approve", "docs", "--volume", "test", "--interactive"],
            input="n\n", text=True, capture_output=True, cwd=self.repo, env=self.env)
        self.assertNotEqual(result.returncode, 0)
        self.assertLess(result.stdout.index("88 remaining"), result.stdout.index("Approve attempt 2"))
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "rejected")

    def test_changed_task_model_invalidates_approval(self):
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--simple")
        state = self.status()
        state["tasks"]["docs"]["worker"]["model"] = "changed"
        (root / "state.json").write_text(json.dumps(state))
        self.flow("dispatch", ok=False)
        self.assertEqual(self.status()["tasks"]["docs"]["runs"], [])
