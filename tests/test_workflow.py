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
            self.flow("accept", key, "--patch-sha256", result["patch_sha256"], ok=False)
            self.flow("review", key)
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
        task.update(issue=None, title="Task", body="body")
        repo = dict(full_name="owner/project")
        branch = "aura/epic-8-" + head[:12]
        pr = dict(html_url="https://example.invalid/pr/1", state="open", draft=False,
                  base=dict(ref="main", repo=repo, sha=state["base"]),
                  head=dict(sha=head, ref=branch, repo=repo))
        remote = (state["base"] + " refs/heads/main").encode()
        existing = (head + " refs/heads/" + branch).encode()
        with patch("workflow.git", side_effect=[remote, existing, remote]), \
                patch("workflow.validate_integration"), \
                patch("workflow.github", side_effect=[[], dict(pr, head=dict(pr["head"], sha="other"))]), \
                self.assertRaises(ValueError):
            publish(self.root, state, head)
        self.assertNotIn("url", state["publication"])
        with patch("workflow.git", return_value=b"other refs/heads/main"), self.assertRaises(ValueError):
            publish(self.root, state, head)
        with patch("workflow.git", side_effect=[remote, existing]), patch("workflow.validate_integration"), \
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
        self.flow("review", "one", "one", ok=False)
        self.flow("review", "one", "two")
        self.assertEqual(self.status()["reviewer_usage"], dict(sessions=1, tokens=23,
                                                            cached_input_tokens=5, unknown_usage=0))
        for key in ("one", "two"):
            task = self.status()["tasks"][key]
            result = json.loads((root / task["runs"][0] / "result.json").read_text())
            self.flow("accept", key, "--patch-sha256", result["patch_sha256"], ok=(key == "one"))
        state = self.status()
        self.assertEqual(state["head"], state["tasks"]["one"]["commit"])
        self.assertEqual(state["tasks"]["two"]["state"], "review")

    def test_nested_retry_checks_isolation_before_second_reservation(self):
        from test_runner import DOCKER
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([dict(id="fixture", title="demo", scope="demo",
                                         acceptance="demo", verification="demo")]))
        self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main",
                  "--operator-sandbox", "nested-v1")
        self.tool("docker", DOCKER.replace('case "$1" in', '''case "$1" in
    run)
        case "$*" in
            *"/aura-control/forbidden"*'readiness'*) echo probe >> "$HOME/events";;
            *) exit 99;;
        esac
        test ! -f "$HOME/once"; exit;;
    create) echo create >> "$HOME/events"; touch "$HOME/once"; exit 125;;
esac
case "$1" in'''))
        self.flow("approve", "fixture", "--volume", "my-volume")
        self.flow("dispatch", "--retries", "1", ok=False)
        self.assertEqual((self.root / "events").read_text().splitlines(), ["probe", "create", "probe"])
        self.assertEqual(len(self.status()["attempts"]), 1)

    def test_retry_and_completed_run_recovery(self):
        from pathlib import Path
        from test_runner import DOCKER
        task = dict(id="fixture", title="demo", scope="demo", acceptance="demo", verification="demo")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([task]))
        (self.repo / ".aura/config.json").write_text(json.dumps({"limits": {
            "tokens_per_day": 100, "tokens_per_epic": 100, "attempt_cost_cents": 10}}))
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        self.tool("docker", DOCKER.replace("    create)", '''    create)
        if [ ! -f "$HOME/once" ]; then touch "$HOME/once"; exit 125; fi'''))
        self.flow("approve", "fixture", "--volume", "my-volume")
        self.flow("dispatch", "--retries", "1")
        state = self.status()
        task = state["tasks"]["fixture"]
        self.assertEqual(len(task["runs"]), 2)
        self.assertEqual(state["usage"]["estimated_cents"], 20)
        self.assertEqual(state["usage"]["unknown_usage"], 1)
        first = json.loads((root / task["runs"][0] / "result.json").read_bytes())
        self.assertEqual(first["usage"], dict(input_tokens=0, output_tokens=0))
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
        from monitor import snapshot
        item = snapshot(root, self.status())["tasks"]["docs"]
        self.assertEqual(item["operator_usage"]["tokens"], 24)
        self.assertEqual(item["repeat_usage"], dict(tokens=12, cached_input_tokens=7, unknown_usage=0))
        self.assertIn("fix", (self.root / "prompt").read_text())
        self.assertIn("+original\n+revised", (run / "changes.patch").read_text())
        self.flow("review", "docs")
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

    def test_ambiguous_exit_never_relaunches_operator(self):
        import subprocess
        from pathlib import Path
        for stage, code in (("verify", 75), ("verify", 125), ("operator", 125)):
            with self.subTest(stage=stage, code=code):
                verifier = self.repo / ".aura/verify.sh"
                verifier.write_text(f"exit {code if stage == 'verify' else 0}\n")
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                                "commit", "-qam", "test"], cwd=self.repo, check=True, env=self.env)
                self.tool("codex", '#!/bin/sh\necho call >> "$HOME/calls"\ntouch result\n'
                          + f"exit {code if stage == 'operator' else 0}\n")
                plan = self.root / "plan.json"
                plan.write_text(json.dumps([dict(id="one", title="A", scope="B",
                                                 acceptance="C", verification="D")]))
                root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
                self.flow("approve", "one", "--volume", "test-vol")
                self.flow("dispatch", "--retries", "2", ok=False)
                task = self.status()["tasks"]["one"]
                self.assertEqual(len(task["runs"]), 1)
                self.assertEqual((self.root / "calls").read_text(), "call\n")
                (self.root / "calls").unlink()
                run = root / task["runs"][0]
                report = json.loads((run / "result.json").read_bytes())
                self.assertEqual(report["exit_code"], code)
                if stage == "verify":
                    self.assertEqual(report["status"], "verification_failed")
                    self.assertTrue((run / "changes.patch").exists())
                self.flow("reverify", "one", ok=False)
                self.flow("reverify", "one", ok=False)
                self.assertEqual((run / "recheck").exists(), stage == "verify")
                self.assertEqual(self.status()["tasks"]["one"]["state"], "failed")
                self.flow("archive")

    def test_invalid_or_stale_reviews_fail_closed(self):
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("dispatch")
        run = root / self.status()["tasks"]["docs"]["runs"][0]
        report = run / "result.json"
        args = ("accept", "docs", "--patch-sha256", json.loads(report.read_bytes())["patch_sha256"])
        for name in ("verify.log", "changed-files.json"):
            evidence = run / name
            hidden = run / "hidden"
            evidence.rename(hidden)
            self.flow("review", "docs", ok=False)
            self.assertFalse(self.status().get("review_sessions"))
            hidden.rename(evidence)
        self.env["WRONG_HASH"] = "wrong"
        self.flow("review", "docs", ok=False)
        self.flow(*args, ok=False)
        del self.env["WRONG_HASH"]
        self.env["VERDICT_docs"] = "changes_requested"
        self.flow("review", "docs", ok=False)
        self.flow(*args, ok=False)
        del self.env["VERDICT_docs"]
        self.flow("review", "docs")
        log = run / "verify.log"
        original = log.read_bytes()
        log.write_bytes(b"other")
        self.flow(*args, ok=False)
        log.write_bytes(original)
        report.write_bytes(report.read_bytes() + b"\n")
        self.flow(*args, ok=False)

    def test_auto_parks_blocked_work_and_releases_verified_dependencies(self):
        plan = self.root / "plan.json"
        first = dict(id="one", title="one", scope="test", acceptance="test", verification="test")
        plan.write_text(json.dumps([first, dict(first, id="two", title="two"),
                                    dict(first, id="three", title="three", depends_on=["two"])]))
        self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main")
        self.tool("codex", '#!/bin/sh\nhead -1 >> result\n')
        for key in ("one", "two", "three"):
            self.flow("approve", key, "--volume", "test-vol")
        self.env["VERDICT_one"] = "blocked"
        self.flow("auto", "--target", "main", "--hours", 1, "--allow", "result", ok=False)
        state = self.status()
        tasks = state["tasks"]
        self.assertEqual(tasks["one"]["state"], "review")
        self.assertEqual(tasks["two"]["commit"], tasks["three"]["run_base"])
        self.assertEqual(tasks["three"]["state"], "integrated")
        self.assertNotIn("publication", state)

    def test_auto_denies_out_of_scope_and_invalid_grants(self):
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("auto", "--target", "main", "--hours", 1, ok=False)
        for hours, path in (("nan", "result"), ("0", "result"), ("1", ".aura/verify.sh")):
            self.flow("auto", "--target", "main", "--hours", hours, "--allow", path, ok=False)
        self.assertFalse(self.status()["tasks"]["docs"]["runs"])
        self.flow("auto", "--target", "main", "--hours", 1, "--allow", "other", ok=False)
        state = self.status()
        self.assertEqual(state["head"], state["base"])
        self.assertIn("outside", state["tasks"]["docs"]["blocked"])
        self.assertFalse(state["tasks"]["docs"].get("reviews"))

    def test_resume_checks_scope_before_review_or_reuse(self):
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("dispatch")
        flags = ("auto", "--target", "main", "--hours", 1, "--allow", "other", "--correct-once")
        self.flow(*flags, ok=False)
        self.assertFalse(self.status().get("review_sessions"))
        self.flow("reject", "docs", "--reason", "fix")
        self.flow("approve", "docs", "--volume", "test", "--reuse")
        self.flow(*flags, ok=False)
        self.assertEqual(len(self.status()["tasks"]["docs"]["runs"]), 1)

    def test_pending_correction_needs_a_new_grant_and_counts_once(self):
        from workflow import DEFAULT, prepare_correction
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        self.flow("dispatch")
        self.env["VERDICT_docs"] = "changes_requested"
        self.flow("review", "docs", ok=False)
        path = root / "state.json"
        state = json.loads(path.read_bytes())
        prepare_correction(root, state, "docs", DEFAULT, {})
        path.write_text(json.dumps(state))
        self.flow("dispatch", ok=False)
        self.flow("auto", "--target", "main", "--hours", 1, ok=False)
        self.assertEqual(len(self.status()["tasks"]["docs"]["runs"]), 1)
        self.flow("auto", "--target", "main", "--hours", 1, "--correct-once", ok=False)
        self.assertEqual(len(self.status()["tasks"]["docs"]["runs"]), 2)

    def test_auto_correction_bounded_and_reviewed_again(self):
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        self.env["VERDICT_docs"] = "changes_requested"
        self.flow("auto", "--target", "main", "--hours", 1, "--allow", "result",
                  "--correct-once", ok=False)
        task = self.status()["tasks"]["docs"]
        self.assertEqual(len(task["runs"]), 2)
        self.assertEqual(len(task["reviews"]), 2)
        self.assertEqual(task["allowed_files"], ["result"])
        self.assertEqual(task["grant_required"], "correction")
        self.assertEqual(self.status()["reviewer_usage"]["tokens"], 46)
        self.assertEqual(task["state"], "review")
        self.assertIn("Fixture review", (self.root / "prompt").read_text())

    def test_expiry_prevents_launch(self):
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("auto", "--target", "main", "--hours", "0.000000001", "--allow", "result", ok=False)
        self.assertFalse((self.root / "prompt").exists())
        self.assertNotIn("publication", self.status())

    def test_expired_coordinator_terminates_runner(self):
        from unittest.mock import patch, call
        from workflow import run_child
        from autonomy import Expired
        with patch("workflow.subprocess.Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.wait.side_effect = [Expired(), 1]
            with self.assertRaises(Expired):
                run_child(["runner"], ())
            child.terminate.assert_called_once_with()
            self.assertEqual(child.wait.call_args_list, [call(), call(timeout=35)])

    def test_auto_rejects_sensitive_files_and_modes(self):
        from autonomy import check_changes, validate_scope
        for path in ("../escape", "/abs", "LICENSE", ".github/actions.yml", "src/AGENTS.md",
                     "app/src/AndroidManifest.xml", "build.gradle.kts", "src/*.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_scope([path])
        for mode in ("120000", "100755", "160000", "000000"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                check_changes(f":100644 {mode} a b M\0src/file\0".encode(), ["src/file"])

    def test_recover_validates_evidence_and_never_dispatches(self):
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("recover")
        self.assertFalse((self.root / "prompt").exists())
        self.flow("dispatch")
        state = self.status()
        task = state["tasks"]["docs"]
        task["state"] = "running"
        (root / "state.json").write_text(json.dumps(state))
        patch = root / task["runs"][0] / "changes.patch"
        patch.write_bytes(b"corrupt")
        self.flow("recover")
        self.flow("recover")
        current = self.status()["tasks"]["docs"]
        self.assertEqual(current["state"], "interrupted")
        self.assertEqual(current["runs"], task["runs"])

    def test_publication_requires_intact_combined_evidence(self):
        from workflow import validate_integration, DEFAULT
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        self.flow("auto", "--target", "main", "--hours", 1, "--allow", "result")
        state = self.status()
        validate_integration(root, state, DEFAULT)
        log = root / state["tasks"]["docs"]["combined_check"] / "verify.log"
        original = log.read_bytes()
        log.write_text("changed")
        self.assertEqual(self.flow("evidence", ok=False), "")
        with self.assertRaisesRegex(ValueError, "log changed"):
            validate_integration(root, state, DEFAULT)
        log.write_bytes(original)
        report = root / state["tasks"]["docs"]["combined_check"] / "result.json"
        report.write_bytes(report.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            validate_integration(root, state, DEFAULT)

    def test_new_approval_binds_target_dispatch_and_reviewer(self):
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test")
        path = root / "state.json"
        original = path.read_bytes()
        for change in (dict(target="other"), dict(verification_network="none"),
                       dict(dispatch={"jobs": 1, "retries": 3}),
                       dict(reviewer={"model": "other", "reasoning_effort": "low"})):
            state = json.loads(original)
            state.update(change)
            path.write_text(json.dumps(state))
            self.flow("dispatch", ok=False)
            self.assertFalse(self.status()["tasks"]["docs"]["runs"])

    def test_parallel_auto_checks_budget_and_integrates_before_dependent_work(self):
        import subprocess
        plan = self.root / "plan.json"
        task = dict(id="left", title="left", scope="test", acceptance="test", verification="test")
        plan.write_text(json.dumps([task, dict(task, id="right", title="right"),
                                    dict(task, id="final", title="final", depends_on=["left", "right"])]))
        (self.repo / ".aura/config.json").write_text(json.dumps({
            "dispatch": {"jobs": 2}, "limits": {"attempts_per_epic": 3}}))
        self.tool("codex", """#!/bin/sh
set -eu
read -r name
cat >/dev/null
if test "$name" = final; then
    cat result right > final
else
    touch "$HOME/$name.started"
    i=0
    until test -f "$HOME/left.started" && test -f "$HOME/right.started"; do
        i=$((i + 1))
        if test "$i" -gt 200; then exit 7; fi
        sleep 0.02
    done
    if test "$name" = left; then echo left > result; else echo right > right; fi
fi
""")
        (self.repo / ".aura/verify.sh").write_text("test -f result || test -f right\n")
        subprocess.run(["git", "commit", "-qam", "independent verifier"], check=True, env=self.env, cwd=self.repo)
        from pathlib import Path
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        for key in ("left", "right", "final"):
            self.flow("approve", key, "--volume", key + "-vol", "--allow", "result" if key == "left" else key)
        flags = ("auto", "--target", "main", "--hours", "1", "--shared-review")
        self.flow(*flags, "--jobs", "2", "--allow", "result", ok=False)
        self.flow(*flags, "--jobs", "3", ok=False)
        self.assertFalse((self.root / "left.started").exists())
        self.flow(*flags, "--jobs", "2")
        state = self.status()
        left, right, final = state["tasks"].values()
        self.assertEqual(left["run_base"], right["run_base"])
        self.assertEqual(left["review"]["session"], right["review"]["session"])
        self.assertNotEqual(right["review"]["session"], final["review"]["session"])
        self.assertEqual(final["run_base"], right["commit"])
        self.assertEqual(final["commit"], state["head"])
        self.assertEqual(state["usage"]["attempts"], 3)
        self.assertEqual(state["reviewer_usage"]["sessions"], 2)
        # Simulate a scheduler recording a dependent candidate on its sibling's base.
        from workflow import DEFAULT, approval, validate_integration
        right["depends"] = ["left"]
        right["approval"] = approval(state, right)
        with self.assertRaisesRegex(ValueError, "omits a required integration"):
            validate_integration(root, state, DEFAULT)

    def test_parallel_sibling_scope_is_enforced_before_verification(self):
        from pathlib import Path
        plan = self.root / "plan.json"
        task = dict(id="left", title="left", scope="test", acceptance="test", verification="test")
        plan.write_text(json.dumps([task, dict(task, id="right", title="right")]))
        (self.repo / ".aura/config.json").write_text(json.dumps({"dispatch": {"jobs": 2}}))
        self.tool("codex", '#!/bin/sh\ncat >/dev/null\necho sibling > result\n')
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        self.flow("approve", "left", "--volume", "first", "--allow", "left")
        self.flow("approve", "right", "--volume", "second", "--allow", "result")
        self.flow("auto", "--target", "main", "--hours", 1, "--jobs", 2, "--shared-review", ok=False)
        state = self.status()
        left, right = state["tasks"].values()
        run = root / left["runs"][0]
        self.assertEqual(json.loads((run / "result.json").read_bytes())["status"], "scope_blocked")
        self.assertFalse((run / "verify.log").exists())
        self.assertFalse(left.get("review"))
        self.assertEqual(right["state"], "integrated")
        self.assertEqual(state["grants"][-1]["paths"], ["left", "result"])

    def test_file_boundaries_survive_guided_dispatch_and_detect_edits(self):
        root = self.efficiency_plan()
        args = ("approve", "docs", "--volume", "test")
        self.flow(*args, "--allow", "LICENSE", ok=False)
        self.flow(*args, "--allow", "other")
        original = (root / "state.json").read_bytes()
        state = json.loads(original)
        state["tasks"]["docs"]["allowed_files"].append("result")
        (root / "state.json").write_text(json.dumps(state))
        self.flow("dispatch", ok=False)
        self.flow("auto", "--target", "main", "--hours", 1, ok=False)
        self.assertFalse((self.root / "prompt").exists())
        (root / "state.json").write_bytes(original)
        self.flow("dispatch", ok=False)
        task = self.status()["tasks"]["docs"]
        self.assertEqual(task["state"], "failed")
        self.assertIn('Only change these files: ["other"]', (self.root / "prompt").read_text())

    def interrupted_checkpoint(self):
        from test_runner import DOCKER
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        # The fake Docker client runs under the fixture runner. Save the coordinator
        # snapshot at verifier entry and abruptly lose the runner before its finally.
        self.env["FIXTURE_STATE"] = str(root / "state.json")
        self.tool("docker", DOCKER.replace("    run)", '''    run)
        cp "$FIXTURE_STATE" "$HOME/at-verification" || exit 99
        grep -aq '/run.py' "/proc/$PPID/cmdline" || exit 99
        kill -KILL "$PPID"
        exit 0'''))
        self.flow("auto", "--target", "main", "--hours", 1, "--session-tokens", 50, ok=False)
        self.tool("docker", DOCKER)
        self.tool("codex", '#!/bin/sh\ntouch "$HOME/extra-operator"\nexit 1\n')
        state = json.loads((self.root / "at-verification").read_bytes())
        run = root / state["tasks"]["docs"]["runs"][0]
        report = json.loads((run / "result.json").read_bytes())
        self.assertEqual((report["stage"], report["status"]), ("verification", "running"))
        self.assertEqual(report["usage"], dict(input_tokens=10, cached_input_tokens=7, output_tokens=2))
        return root, run, state, report

    def test_legacy_interruption_preserves_original_and_requires_review(self):
        from monitor import snapshot
        root, run, state, report = self.interrupted_checkpoint()
        # Replay 0.7.0 loss of both processes. Only the closed log has usage.
        del report["usage"]
        (run / "result.json").write_text(json.dumps(report))
        (root / "state.json").write_text(json.dumps(state))
        original = {p: p.read_bytes() for p in run.iterdir()}
        (run / "worker.log").write_text("no completed turn")
        self.assertEqual(self.status()["usage"]["unknown_usage"], 1)
        (run / "worker.log").write_bytes(original[run / "worker.log"])
        self.flow("recover")
        self.flow("recover")
        recovered = self.status()
        self.assertEqual(recovered["tasks"]["docs"]["state"], "interrupted")
        live = snapshot(root, recovered)
        self.assertEqual(live["tasks"]["docs"]["next_action"], "inspect_then_reverify")
        for usage in (live["tasks"]["docs"]["operator_usage"], live["session"]["usage"],
                      live["usage"], recovered["usage"]):
            self.assertEqual((usage["tokens"], usage["unknown_usage"]), (12, 0))
        self.flow("review", "docs", ok=False)
        self.flow("reverify", "docs")
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "review")
        self.assertEqual((run / "recheck/changes.patch").read_bytes(), original[run / "changes.patch"])
        self.flow("reverify", "docs", ok=False)
        accept = ("accept", "docs", "--patch-sha256", report["patch_sha256"])
        self.flow(*accept, ok=False)
        self.flow("review", "docs")
        (run / "worker.log").write_bytes(b"changed")
        self.flow(*accept, ok=False)
        (run / "worker.log").write_bytes(original[run / "worker.log"])
        self.flow(*accept)
        self.assertTrue(json.loads(self.flow("evidence"))["integrations"][0]["reverified"])
        self.assertEqual(self.status()["attempts"], state["attempts"])
        self.assertFalse((self.root / "extra-operator").exists())
        for path, data in original.items():
            self.assertEqual(path.read_bytes(), data)

    def test_interrupted_recheck_rejects_inconsistent_evidence_before_launch(self):
        root, run, state, report = self.interrupted_checkpoint()
        def refused():
            self.flow("reverify", "docs", ok=False)
            self.assertFalse((run / "recheck").exists())
            self.assertFalse((self.root / "extra-operator").exists())
        for key, value in (("exit_code", 0), ("stage", "operator"), ("schema_version", 0),
                           ("tree", "other"), ("base", "other"), ("image", "other"),
                           ("verification_network", "none"), ("verifier_sha256", "other"),
                           ("policy_base", "other"), ("input_sha256", "other"),
                           ("patch_sha256", "other"), ("status", "operator_failed")):
            with self.subTest(key=key):
                (run / "result.json").write_text(json.dumps(dict(report, **{key: value})))
                refused()
        (run / "result.json").write_text(json.dumps(report))
        for name in ("assignment.md", "changes.patch", "changed-files.json", "base.txt"):
            path = run / name
            before = path.read_bytes()
            path.write_bytes(b"changed")
            refused()
            path.write_bytes(before)
        for name in ("worker.log", "verify.log"):
            path = run / name
            before = path.read_bytes()
            path.unlink()
            refused()
            path.write_bytes(before)
        (run / "worker-output.partial").touch()
        refused()
        (run / "worker-output.partial").unlink()
        saved = (root / "state.json").read_bytes()
        from unittest.mock import Mock
        import workflow
        changed = json.loads(saved)
        task = changed["tasks"]["docs"]
        task.update(issue=50, revision="original")
        task["approval"] = workflow.approval(changed, task)
        policy = workflow.Policy()
        policy.validate_issue = Mock(return_value="revised")
        with self.assertRaisesRegex(ValueError, "revision changed"):
            workflow.reverify(root, changed, task, policy, self.fail, ())
        policy.validate_issue.assert_called_once()
        self.assertFalse((run / "recheck").exists())
        for field in ("attempts", "grants", "approval", "allowed_files"):
            modified = json.loads(saved)
            target = modified if field in modified else modified["tasks"]["docs"]
            target[field] = []
            (root / "state.json").write_text(json.dumps(modified))
            refused()
        modified = json.loads(saved)
        modified["grants"][0]["paths"] = ["elsewhere"]
        (root / "state.json").write_text(json.dumps(modified))
        refused()
        (root / "state.json").write_bytes(saved)
        # A live coordinator can record 'failed' when just the runner dies.
        self.flow("reverify", "docs")
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "review")

    def test_interrupted_verifier_recheck_failure_stays_blocked(self):
        from test_runner import DOCKER
        root, run, state, report = self.interrupted_checkpoint()
        report.update(status="interrupted_or_failed", usage=None)
        (run / "result.json").write_text(json.dumps(report))
        self.assertEqual(self.status()["usage"]["unknown_usage"], 1)
        self.tool("docker", DOCKER.replace("    run)", "    run) exit 75"))
        self.flow("reverify", "docs", ok=False)
        self.assertEqual(json.loads((run / "recheck/result.json").read_bytes())["exit_code"], 75)
        self.flow("reverify", "docs", ok=False)
        self.flow("review", "docs", ok=False)
        self.assertEqual(self.status()["attempts"], state["attempts"])
        self.assertFalse((self.root / "extra-operator").exists())

    def test_explicit_reverification_preserves_both_logs_and_one_operator(self):
        import subprocess
        verifier = self.repo / ".aura/verify.sh"
        verifier.write_text('test -f result || exit 1\necho checking\nexit "${FIXTURE_EXIT:-0}"\n')
        subprocess.run(["git", "commit", "-qam", "transient verifier"], cwd=self.repo, env=self.env, check=True)
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        self.env["FIXTURE_EXIT"] = "125"
        self.flow("dispatch", "--retries", 2, ok=False)
        task = self.status()["tasks"]["docs"]
        run = root / task["runs"][0]
        original = (run / "result.json").read_bytes()
        patch = run / "changes.patch"
        data = patch.read_bytes()
        patch.write_bytes(data + b"\n")
        self.flow("reverify", "docs", ok=False)
        self.assertFalse((run / "recheck").exists())
        patch.write_bytes(data)
        del self.env["FIXTURE_EXIT"]
        self.tool("codex", "#!/bin/sh\ntouch \"$HOME/unexpected\"\nexit 1\n")
        self.flow("reverify", "docs")
        self.assertEqual(self.flow("evidence", ok=False), "")
        self.flow("reverify", "docs", ok=False)
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "review")
        self.assertFalse((self.root / "unexpected").exists())
        self.assertEqual((run / "result.json").read_bytes(), original)
        self.assertEqual(self.status()["usage"]["attempts"], 1)
        accept = ("accept", "docs", "--patch-sha256", json.loads(original)["patch_sha256"])
        self.flow(*accept, ok=False)
        self.flow("review", "docs")
        for log in (run / "verify.log", run / "recheck/verify.log", run / "recheck/result.json"):
            before = log.read_bytes()
            log.write_bytes(before + b"\n")
            self.flow(*accept, ok=False)
            log.write_bytes(before)
        self.flow(*accept)
        self.assertEqual(self.status()["tasks"]["docs"]["state"], "integrated")
        self.assertTrue(json.loads(self.flow("evidence"))["integrations"][0]["reverified"])

    def test_resume_only_reviews_selected_candidate_and_binds_evidence(self):
        plan = self.root / "plan.json"
        task = dict(id="one", title="demo", scope="demo", acceptance="demo", verification="demo")
        plan.write_text(json.dumps([task, dict(task, id="two")]))
        from pathlib import Path
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        for key in ("one", "two"):
            self.flow("approve", key, "--volume", "test", "--allow", "result")
        self.flow("dispatch", "--jobs", "1")
        run = root / self.status()["tasks"]["one"]["runs"][-1]
        args = ("resume", "one", "--hours", 1, "--session-tokens", 40, "--target", "main")
        self.flow(*args, "--draft", ok=False)
        self.flow("resume", "two", *args[2:], ok=False)
        original = (root / "state.json").read_bytes()
        preview = json.loads(self.flow(*args))
        self.assertEqual(preview["operator_attempts"], 0)
        self.assertEqual(preview["review_sessions"], 1)
        evidence = run / "verify.log"
        before = evidence.read_bytes()
        evidence.write_bytes(before + b"changed")
        self.flow(*args, "--confirm", preview["receipt"], ok=False)
        self.assertEqual((root / "state.json").read_bytes(), original)
        evidence.write_bytes(before)
        self.flow(*args, "--confirm", preview["receipt"])
        state = self.status()
        self.assertEqual(state["tasks"]["one"]["state"], "integrated")
        self.assertEqual(state["tasks"]["two"]["state"], "approved")
        self.assertEqual(state["tasks"]["two"]["runs"], [])
        self.assertEqual(len(state["review_sessions"]), 1)

    def test_limit_prompt_resumes_only_review_outside_lease(self):
        import os
        from unittest.mock import patch
        import workflow
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        original = (self.bin / "fixture-review").read_text()
        self.tool("fixture-review", "#!/bin/sh\necho 'ERROR: usage limit reached'\nexit 1\n")

        def wait(seconds, cancellation):
            self.assertEqual(seconds, 180)
            state = self.status()
            self.assertEqual(state["grants"][-1]["outcome"], "blocked")
            self.assertEqual(len(state["grants"]), 1)
            self.tool("fixture-review", original)

        argv = ["--github", "owner/project", "--epic", "8", "auto", "--target", "main",
                "--profile", "quick", "--session-tokens", "90"]
        with patch.dict(os.environ, self.env, clear=True), patch("workflow.wait_delay", side_effect=wait) as asleep, \
                patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), \
                patch("sys.stderr.isatty", return_value=True), patch("builtins.input", side_effect=["3", "yes"]):
            self.assertEqual(workflow.main(argv=argv), 0)
            asleep.assert_called_once()
        state = self.status()
        self.assertEqual(state["tasks"]["docs"]["state"], "integrated")
        self.assertEqual(len(state["attempts"]), 1)
        self.assertEqual(len(state["review_sessions"]), 2)
        plan = state["grants"][-1]["continuation"]
        self.assertEqual(plan["provider_hint"], "quota")
        self.assertEqual(plan["session_tokens"], 90)
        self.assertEqual(plan["operator_attempts"], 0)

    def test_unknown_operator_prompt_requires_specific_consent_and_waits_at_most_once(self):
        import os
        from unittest.mock import patch
        import workflow
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        self.tool("codex", "#!/bin/sh\ncat >/dev/null\necho 'ERROR: quota exceeded'\nexit 1\n")
        argv = ["--github", "owner/project", "--epic", "8", "auto", "--target", "main",
                "--profile", "quick"]
        with patch.dict(os.environ, self.env, clear=True), patch("workflow.wait_delay") as asleep, \
                patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), \
                patch("sys.stderr.isatty", return_value=True), patch("builtins.input", side_effect=["2", "yes"]):
            with self.assertRaisesRegex(SystemExit, "Publication withheld"):
                workflow.main(argv=argv)
            asleep.assert_not_called()
            self.assertEqual(len(self.status()["attempts"]), 1)
            retry = ["retry", "docs", "--target", "main", "--profile", "quick", "--wait-minutes", "2"]
            plan = json.loads(self.flow(*retry))
            with self.assertRaisesRegex(SystemExit, "Retry did not yield"):
                workflow.main(argv=[*argv[:4], *retry, "--accept-unknown", "--confirm", plan["receipt"]])
            asleep.assert_called_once()
            self.assertEqual(asleep.call_args.args[0], 120)
        state = self.status()
        self.assertEqual(len(state["attempts"]), 2)
        self.assertEqual(state["combined_usage"]["unknown_usage"], 2)

    def test_rate_limit_confirmation_rechecks_evidence_and_unknown_usage(self):
        import os
        from unittest.mock import patch
        import workflow
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        self.tool("codex", "#!/bin/sh\ncat >/dev/null\necho 'ERROR: 429 too many requests'\nexit 1\n")
        self.flow("auto", "--target", "main", "--profile", "quick", "--session-tokens", 90, ok=False)
        args = ["retry", "docs", "--target", "main", "--profile", "standard", "--wait-minutes"]
        for minutes in ("0", "10081"):
            self.flow(*args, minutes, ok=False)
        plan = json.loads(self.flow(*args, "4"))
        self.assertTrue(plan["acknowledge_unknown"])
        self.assertEqual(plan["session_tokens"], 90)
        argv = ["--github", "owner/project", "--epic", "8", *args, "4", "--confirm", plan["receipt"]]
        with patch.dict(os.environ, self.env, clear=True), patch("workflow.wait_delay") as asleep:
            with self.assertRaisesRegex(SystemExit, "accept-unknown"):
                workflow.main(argv=argv)
            argv.append("--accept-unknown")
            with self.assertRaisesRegex(SystemExit, "changed"):
                workflow.main(argv=[s if s != "4" else "5" for s in argv])
            asleep.assert_not_called()
            asleep.side_effect = KeyboardInterrupt
            with self.assertRaisesRegex(SystemExit, "cancelled"):
                workflow.main(argv=argv)
            asleep.side_effect = lambda *_: (root / plan["run"] / "worker.log").write_text("changed")
            with self.assertRaisesRegex(SystemExit, "changed"):
                workflow.main(argv=argv)
        self.assertEqual(len(self.status()["attempts"]), 1)

    def test_pending_usage_is_distinct_from_unavailable_or_reported_zero(self):
        import monitor
        from unittest.mock import patch
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        state = self.status()
        task = state["tasks"]["docs"]
        task.update(state="running", runs=["test"])
        run = root / "test"
        run.mkdir()
        result = dict(status="running", stage="operator")
        with patch("monitor.autonomy.active", return_value=True):
            for expected, data in [("pending", result), ("unavailable", dict(result, usage=None)),
                                   ("reported", dict(result, usage=dict(input_tokens=0, output_tokens=0)))]:
                (run / "result.json").write_text(json.dumps(data))
                self.assertEqual(monitor.snapshot(root, state)["tasks"]["docs"]["telemetry"], expected)

    def test_session_threshold_pauses_before_review_and_resumes_without_operator(self):
        from monitor import snapshot
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        args = ("auto", "--target", "main", "--hours", 1, "--session-tokens")
        self.flow(*args, 12, ok=False)
        state = self.status()
        session = snapshot(root, state)["session"]
        self.assertEqual(session["token_stop"], "threshold_reached")
        self.assertEqual(session["usage"], dict(operators=1, reviews=0, tokens=12,
                                               cached_input_tokens=7, unknown_usage=0))
        self.assertEqual(state["tasks"]["docs"]["state"], "review")
        self.flow(*args, 10)
        state = self.status()
        session = snapshot(root, state)["session"]
        self.assertEqual(state["combined_usage"], dict(tokens=35, cached_input_tokens=12, grants=2,
                         initial_session_threshold=12, difference_from_initial=-23, unknown_usage=0))
        self.assertEqual(session["usage"], dict(operators=0, reviews=1, tokens=23,
                                               cached_input_tokens=5, unknown_usage=0))
        self.assertEqual(state["usage"]["attempts"], 1)
        self.assertEqual(state["tasks"]["docs"]["state"], "integrated")

    def test_reviewer_usage_prevents_automatic_correction_at_threshold(self):
        self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        self.env["VERDICT_docs"] = "changes_requested"
        self.flow("auto", "--target", "main", "--hours", 1, "--correct-once", "--session-tokens", 35, ok=False)
        state = self.status()
        self.assertEqual(state["grants"][-1]["token_stop"], "threshold_reached")
        self.assertEqual(state["tasks"]["docs"]["review"]["verdict"], "changes_requested")
        self.assertEqual(state["usage"]["attempts"], 1)
        self.assertNotIn("corrections", state["grants"][-1])

    def test_interruption_after_git_ref_does_not_authorize_or_repeat_provider_work(self):
        import subprocess
        import sys
        from test_runner import SRC
        from workflow import git
        root = self.efficiency_plan()
        self.flow("approve", "docs", "--volume", "test", "--allow", "result")
        # Exit the disposable coordinator without running finally blocks.
        crash = """
import os, sys
sys.path.insert(0, sys.argv[1])
import workflow
real_git = workflow.git

def interrupt_after_write(repo, *args, **kwargs):
    result = real_git(repo, *args, **kwargs)
    if args[0] == "update-ref" and args[1] == "refs/aura/integrated/docs":
        os._exit(79)
    return result

workflow.git = interrupt_after_write
workflow.main(argv=["--github", "owner/project", "--epic", "8",
                    "auto", "--target", "main", "--hours", "1"])
"""
        proc = subprocess.run([sys.executable, "-IB", "-c", crash, str(SRC)], cwd=self.repo,
                              env=self.env, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 79, proc.stderr)
        self.assertTrue(git(root / "objects.git", "rev-parse", "refs/aura/integrated/docs"))
        state = self.status()
        self.assertEqual(state["tasks"]["docs"]["stage"], "combined_verification")
        self.flow("recover")
        recovered = self.status()
        self.assertEqual(recovered["head"], state["base"])
        self.assertEqual(recovered["tasks"]["docs"]["state"], "review")
        self.flow("evidence", ok=False)
        self.flow("auto", "--target", "main", "--hours", 1)
        final = self.status()
        self.assertEqual(final["usage"]["attempts"], 1)
        self.assertEqual(final["reviewer_usage"]["sessions"], 1)
        self.assertEqual(len(list(root.glob("combined-*/result.json"))), 2)
        self.assertEqual(json.loads(self.flow("evidence"))["head"], final["head"])

    def test_resuming_dependency_requires_intact_reviewed_history_before_spending(self):
        from pathlib import Path
        first = dict(id="first", title="first", scope="add", acceptance="check", verification="verify")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([first, dict(first, id="second", title="second", depends_on=["first"])]))
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        self.tool("codex", '#!/bin/sh\nhead -1 >> result\necho call >> "$HOME/calls"\n')
        for key in ("first", "second"):
            self.flow("approve", key, "--volume", "slot", "--allow", "result")
        self.flow("dispatch")
        self.flow("review", "first")
        patch = self.status()["tasks"]["first"]["review"]["candidate"]["patch_sha256"]
        self.flow("accept", "first", "--patch-sha256", patch)
        path = root / "state.json"
        state = json.loads(path.read_bytes())
        integrated = state["tasks"]["first"]
        integrated.pop("review")
        integrated.pop("reviews")
        path.write_text(json.dumps(state))
        for args in (("dispatch",), ("auto", "--target", "main", "--hours", "1")):
            self.flow(*args, ok=False)
            self.assertEqual(self.status()["usage"]["attempts"], 1)
        self.flow("review", "first")
        combined = root / integrated["combined_check"] / "verify.log"
        data = combined.read_bytes()
        combined.write_text("changed")
        self.flow("dispatch", ok=False)
        self.assertEqual((self.root / "calls").read_text(), "call\n")
        combined.write_bytes(data)
        self.flow("auto", "--target", "main", "--hours", "1")
        self.assertEqual((self.root / "calls").read_text(), "call\ncall\n")
        self.assertEqual(self.status()["tasks"]["second"]["state"], "integrated")

    def test_disk_full_after_ref_update_cannot_release_dependent_work(self):
        import subprocess
        import sys
        from pathlib import Path
        from test_runner import SRC
        first = dict(id="first", title="first", scope="add", acceptance="check", verification="verify")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([first, dict(first, id="second", title="second", depends_on=["first"])]))
        root = Path(self.flow("plan", "--plan", plan, "--image", "fixture", "--target", "main"))
        self.tool("codex", '#!/bin/sh\nhead -1 >> result\n')
        for key in ("first", "second"):
            self.flow("approve", key, "--volume", "slot", "--allow", "result")
        failure = """
import errno, sys
sys.path.insert(0, sys.argv[1])
import workflow
save = workflow.save

def fail_commit(path, data):
    if path.name == "state.json" and data["tasks"]["first"]["state"] == "integrated":
        raise OSError(errno.ENOSPC, "disk full")
    save(path, data)

workflow.save = fail_commit
workflow.main(argv=["--github", "owner/project", "--epic", "8",
                    "auto", "--target", "main", "--hours", "1"])
"""
        proc = subprocess.run([sys.executable, "-IB", "-c", failure, str(SRC)], cwd=self.repo,
                              env=self.env, capture_output=True, timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"disk full", proc.stderr)
        self.assertNotIn(b"first integrated", proc.stdout)
        self.flow("recover")
        saved = self.status()
        self.assertEqual(saved["head"], saved["base"])
        self.assertEqual(saved["tasks"]["first"]["state"], "review")
        self.assertFalse(saved["tasks"]["second"]["runs"])
        self.assertEqual(saved["usage"]["attempts"], 1)
        self.flow("auto", "--target", "main", "--hours", "1")
        final = self.status()
        self.assertEqual(final["usage"]["attempts"], 2)
        self.assertEqual(final["reviewer_usage"]["sessions"], 2)
        self.assertEqual(final["tasks"]["second"]["run_base"], final["tasks"]["first"]["commit"])
        self.assertEqual(len(list(root.glob("combined-*/result.json"))), 3)
