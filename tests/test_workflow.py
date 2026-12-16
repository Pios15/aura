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
