import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch

from test_runner import Fixture, SRC
from commands import parse, options, review_options
from runtime import digest


class CliTests(Fixture):
    def setUp(self):
        super().setUp()
        self.source = self.root / "aura"
        self.source.mkdir()
        shutil.copytree(SRC, self.source / "skills/aura")
        for name in ("plugin.json", "aura"):
            shutil.copy(SRC.parents[1] / name, self.source / name)
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c",
                     "user.email=test@localhost", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=self.source, check=True, env=self.env)
        self.project = dict(github="owner/project", target="main", image="fixture", volume_prefix="test-")
        (self.repo / ".aura/project.json").write_text(json.dumps(self.project))

    def aura(self, *args):
        return subprocess.run([self.source / "aura", *args], cwd=self.repo, env=self.env,
                              text=True, capture_output=True, timeout=30)

    def test_install_verify_and_preview_offline(self):
        result = self.aura("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.aura("verify").returncode, 0)
        plan = [dict(id="docs", title="Document", scope="docs", acceptance="Read", verification="Check")]
        (self.repo / "plan.json").write_text(json.dumps(plan))
        result = self.aura("preview", "42")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("<!-- aura:42/docs -->", result.stdout)
        lock = self.repo / ".aura/aura.lock"
        metadata = json.loads(lock.read_text())
        metadata["files"]["run.py"] = "changed"
        lock.write_text(json.dumps(metadata))
        self.assertNotEqual(self.aura("verify").returncode, 0)

    def test_operator_slot_and_confirmation(self):
        args = parse(["approve", "42", "docs", "--slot", "2"])
        self.assertEqual(options(args, self.project), ["docs", "--volume", "test-2"])
        scoped = parse(["approve", "42", "docs", "--allow", "a", "--allow", "b"])
        self.assertEqual(options(scoped, self.project)[-4:], ["--allow", "a", "--allow", "b"])
        run = self.root / "attempt"
        run.mkdir()
        candidate = run / "changes.patch"
        candidate.write_bytes(b"first")
        state = dict(tasks=dict(docs=dict(state="review", runs=["attempt"])))
        with patch("commands.confirm", side_effect=lambda _: candidate.write_bytes(b"second")):
            result = review_options("accept", self.root, state, "docs")
        self.assertEqual(result[-1], digest(b"first"))
        with patch("sys.stdin.isatty", return_value=False), self.assertRaises(ValueError):
            review_options("accept", self.root, state, "docs")

    def test_short_budget_and_operator_options(self):
        plan = options(parse(["plan", "8", "--tokens", "500", "--model", "custom"]), self.project)
        self.assertEqual(plan[-4:], ["--tokens", "500", "--model", "custom"])
        args = parse(["approve", "8", "docs", "--simple", "--reuse"])
        self.assertEqual(options(args, self.project)[-2:], ["--simple", "--reuse"])

    def test_shared_review_forwards_task_ids_to_engine(self):
        state = dict(tasks={key: dict(state="review", runs=[key], run_base="abc")
                            for key in ("one", "two")})
        ids = parse(["review", "8", "one", "two"]).task
        self.assertEqual(review_options("review", self.root, state, ids), ids)

    def test_locked_do_and_status(self):
        self.assertEqual(self.aura("install").returncode, 0)
        import subprocess
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        args = ["do", "Create result", "--epic", "77", "--hours", "1", "--allow", "result"]
        result = self.aura(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("integrated", self.aura("status", "77").stdout)
        self.assertNotEqual(self.aura(*args).returncode, 0)
        self.assertFalse((self.repo / "result").exists())

    def test_draft_only_with_explicit_grant(self):
        import shlex
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.tool("git", """#!/bin/sh
case " $* " in
  *" ls-remote "*"refs/heads/main ") echo "$(git rev-parse HEAD) refs/heads/main"; exit;;
  *" ls-remote "*) exit 0;;
  *" push "*) for arg do last=$arg; done
    echo "$last" >> "$HOME/pushes"; exit;;
esac
exec """ + shlex.quote(shutil.which("git")) + ' "$@"\n')
        self.tool("gh", """#!/usr/bin/env python3
from pathlib import Path
import json, sys, subprocess
if "--input" not in sys.argv:
    print("[]")
else:
    req = json.load(sys.stdin)
    assert req["draft"] is True
    assert "Create result" not in json.dumps(req)
    sha, branch = Path.home().joinpath("pushes").read_text().strip().split(":refs/heads/")
    assert branch == req["head"]
    repo = dict(full_name="owner/project")
    print(json.dumps(dict(head=dict(sha=sha, ref=branch, repo=repo),
                          base=dict(ref=req["base"], repo=repo, sha=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()), state="open", draft=True,
                          html_url="https://example.invalid/pr/77")))
""")
        args = ["do", "Create result", "--epic", "77", "--hours", "1", "--allow", "result"]
        result = self.aura(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "pushes").exists())
        result = self.aura("auto", "77", "--hours", "1", "--allow", "result", "--draft")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https://example.invalid/pr/77", result.stdout)
        self.assertEqual(len((self.root / "pushes").read_text().splitlines()), 1)

    def doctor_fixture(self):
        from test_runner import DOCKER
        self.tool("gh", "#!/bin/sh\nexit 99\n")
        self.tool("codex", """#!/bin/sh
echo private-identifier >&2
case "$*" in
    "exec --help") echo '--json --ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check --output-schema --output-last-message';;
    "login status") exit 0;;
    *) exit 99;;
esac
""")
        self.tool("docker", DOCKER.replace("    run)", """    run)
        echo "$*" >> "$HOME/slots"
        echo private-identifier >&2
        case "$*" in
            *source=test-2,*) exit 11;;
            *"codex sandbox "*)
                echo "$SANDBOX_DIAGNOSTIC" >&2
                exit "${SANDBOX_EXIT:-0}";;
        esac
        exit 0;;
    ignored)"""))
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)

    def test_full_doctor_checks_each_slot_and_redacts_provider_output(self):
        self.doctor_fixture()
        self.assertEqual(self.aura("doctor").returncode, 0)
        self.assertFalse((self.root / "slots").exists())
        result = self.aura("doctor", "--full", "--slot", "2", "--slot", "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Operator slot 2 failed", result.stderr)
        self.assertIn("Operator slot 1 CLI", result.stdout)
        self.assertNotIn("private-identifier", result.stdout + result.stderr)
        flags = (self.root / "slots").read_text()
        self.assertEqual(flags.count("--network=none"), 3)
        self.assertEqual(flags.count("target=/codex-home,readonly,volume-nocopy"), 2)
        result = self.aura("doctor", "--full")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Unverified", result.stdout)

    def test_full_doctor_rejects_broken_shell_without_credentials_or_model_calls(self):
        self.doctor_fixture()
        self.env["SANDBOX_EXIT"] = "1"
        denied = "Nested namespace creation denied by the host or container policy"
        generic = "Check Codex sandbox support, nested namespaces and container policy"
        cases = (
            ("bwrap: No permissions to create new namespace", denied),
            ("bwrap: No permissions to create a new namespace", denied),
            ("bwrap: Failed to open a file", generic),
        )
        for diagnostic, expected in cases:
            with self.subTest(diagnostic=diagnostic):
                self.env["SANDBOX_DIAGNOSTIC"] = diagnostic
                result = self.aura("doctor", "--full", "--slot", "1")
                self.assertEqual(result.returncode, 1)
                self.assertIn("Operator shell sandbox failed. " + expected, result.stderr)
                for private in (diagnostic, "private-identifier", "aura login"):
                    self.assertNotIn(private, result.stdout + result.stderr)
        runs = (self.root / "slots").read_text().split("run --rm")
        probes = [cmd for cmd in runs if "codex sandbox " in cmd]
        self.assertEqual(len(probes), len(cases))
        for probe in probes:
            self.assertIn("codex sandbox -- true;", probe)
            self.assertIn(" -- touch readiness; test -f readiness", probe)
            self.assertIn("--network=none", probe)
            self.assertIn("--read-only", probe)
            self.assertIn("--cap-drop=ALL", probe)
            self.assertIn("no-new-privileges", probe)
            for forbidden in ("--mount", "unconfined", "codex exec", "login status", "source=test-"):
                self.assertNotIn(forbidden, probe)

    def test_nested_profile_is_pinned_and_operator_only(self):
        from operator_sandbox import PROFILE_SHA
        from test_runner import DOCKER
        self.doctor_fixture()
        self.tool("docker", DOCKER.replace('case "$1" in', '''case "$1" in
    create|run)
        echo "$1" >> "$HOME/stages"
        case "$*" in *unconfined*) exit 95;; esac
        for flag in "$@"; do
            case "$flag" in
                --security-opt=seccomp=*)
                    sha256sum "${flag#--security-opt=seccomp=}" | cut -d' ' -f1 >> "$HOME/stages";;
            esac
        done
        case "$*" in
            *"codex sandbox "*) exit "${SANDBOX_EXIT:-0}";;
            *"codex login status"*) exit 0;;
        esac;;
esac
case "$1" in'''))
        self.tool("codex", """#!/bin/sh
case "$*" in
    "exec --help") echo '--json --ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check --output-schema --output-last-message';;
    "login status") exit 0;;
    *) cat >/dev/null; touch result;;
esac
""")
        args = ("do", "fixture", "--epic", "77", "--profile", "quick", "--allow", "result")
        nested = ("--operator-sandbox", "nested-v1")
        self.assertNotEqual(self.aura(*args, "--operator-sandbox", "unconfined").returncode, 0)
        self.assertIsNone(json.loads(self.aura(*args, "--preview").stdout)["operator_sandbox"])
        plan = json.loads(self.aura(*args, *nested, "--preview").stdout)
        sandbox = dict(name="nested-v1", sha256=PROFILE_SHA)
        self.assertEqual(plan["operator_sandbox"], sandbox)
        stages = self.root / "stages"
        self.env["SANDBOX_EXIT"] = "1"
        denied = self.aura(*args, *nested)
        self.assertNotEqual(denied.returncode, 0)
        self.assertEqual(stages.read_text().splitlines(), ["run", PROFILE_SHA])
        root = self.root / "state/aura" / digest(b"workflow:owner/project:77")
        path = root / "state.json"
        state = json.loads(path.read_bytes())
        self.assertFalse(state.get("attempts"))
        self.assertFalse(state["tasks"]["objective"]["runs"])
        self.assertEqual(state["grants"][0]["operator_sandbox"], sandbox)
        self.assertNotEqual(self.aura("auto", "77", "--profile", "quick", *nested).returncode, 0)
        del self.env["SANDBOX_EXIT"]
        for flags in (nested, ("--epic", "77")):
            stages.write_text("")
            probe = self.aura("doctor", "--full", *flags)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertEqual(stages.read_text().splitlines(), ["run", "run", PROFILE_SHA])
        stages.write_text("")
        path.write_text(json.dumps(dict(state, operator_flags=[])))
        self.assertNotEqual(self.aura("auto", "77", "--profile", "quick").returncode, 0)
        self.assertEqual(stages.read_text(), "")
        path.write_text(json.dumps(state))
        result = self.aura("auto", "77", "--profile", "quick")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        # Probe and Operator use the same filter. Both verifiers use Docker defaults.
        self.assertEqual(stages.read_text().splitlines(), ["run", PROFILE_SHA, "create", PROFILE_SHA, "run", "run"])
        self.assertEqual(json.loads(self.aura("evidence", "77").stdout)["operator_sandbox"], sandbox)
        task = json.loads(path.read_bytes())["tasks"]["objective"]
        manifest = root / task["runs"][0] / "result.json"
        report = json.loads(manifest.read_bytes())
        self.assertEqual(report.pop("operator_seccomp_sha256"), PROFILE_SHA)
        manifest.write_text(json.dumps(report))
        self.assertNotEqual(self.aura("evidence", "77").returncode, 0)

    def test_full_doctor_respects_adapter_volume_claim(self):
        from runtime import claims
        import os
        self.doctor_fixture()
        self.project["adapter"] = "policy.py"
        (self.repo / ".aura/project.json").write_text(json.dumps(self.project))
        state = self.root / "custom-state"
        (self.repo / "policy.py").write_text(
            f"import os\ndef prepare_host(): os.environ['XDG_STATE_HOME'] = {str(state)!r}\n")
        self.assertEqual(self.aura("install").returncode, 0)
        with patch.dict(os.environ, XDG_STATE_HOME=str(state)), claims("volume:test-1"):
            result = self.aura("doctor", "--full")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("claim", result.stderr)
        self.assertFalse((self.root / "slots").exists())

    def test_doctor_rejects_bad_slots_and_incompatible_reviewer(self):
        self.doctor_fixture()
        self.assertNotEqual(self.aura("doctor", "--slot", "1").returncode, 0)
        self.assertNotEqual(self.aura("doctor", "--full", "--slot", "0").returncode, 0)
        self.tool("codex", "#!/bin/sh\necho --json\n")
        result = self.aura("doctor", "--full")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--output-schema", result.stderr)

    def test_background_launch_owns_helpers_and_keeps_review_gate(self):
        import os
        import time
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        for args in (("publish", "77"), ("auto", "77", "--preview"), ("retry", "77", "objective")):
            self.assertNotEqual(self.aura("background", *args).returncode, 0)
        self.tool("codex", """#!/bin/sh
set -eu
cat >/dev/null
python3 -c 'import os; print(os.getsid(0))' > "$HOME/session"
while ! test -f "$HOME/release"; do sleep .05; done
touch result
""")
        self.env["VERDICT_objective"] = "blocked"
        submission = self.aura("background", "do", "private objective", "--epic", "77",
                               "--profile", "quick", "--allow", "result")
        self.assertEqual(submission.returncode, 0, submission.stderr)
        log = Path(submission.stdout.splitlines()[-1])
        try:
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("private objective", submission.stdout)
            deadline = time.monotonic() + 15
            while not (self.root / "session").exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue((self.root / "session").exists(), log.read_text())
            self.assertTrue(json.loads(self.aura("status", "77", "--json").stdout)["active"])
            self.assertNotEqual(int((self.root / "session").read_text()), os.getsid(0))
        finally:
            (self.root / "release").touch()
        state = json.loads(self.aura("watch", "77", "--interval", "1", "--json").stdout.splitlines()[-1])
        self.assertEqual(state["tasks"]["objective"]["verdict"], "blocked")
        self.assertEqual(state["session"]["status"], "blocked")
        self.assertIsNone(state["publication"])
        self.assertEqual(state["usage"]["attempts"], 1)

    def test_cancel_provider_wait_leaves_grants_and_evidence_unchanged(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        self.tool("fixture-review", "#!/bin/sh\necho 'ERROR: usage limit reached'\nexit 1\n")
        failed = self.aura("do", "private objective", "--epic", "77", "--profile", "quick", "--allow", "result")
        self.assertIn("Provider quota", failed.stderr)
        root = self.root / "state/aura" / digest(b"workflow:owner/project:77")
        before = (root / "state.json").read_bytes()
        args = ["resume", "77", "objective", "--profile", "quick", "--wait-minutes", "1"]
        receipt = json.loads(self.aura(*args).stdout)["receipt"]
        command = [self.source / "aura", *args, "--confirm", receipt]
        with subprocess.Popen(command, cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as proc:
            self.assertIn("Waiting until", proc.stdout.readline())
            try:
                stale = (root / "wait.json").read_bytes()
                status = self.aura("status", "77", "--json").stdout
                self.assertNotIn("private objective", status)
                self.assertNotIn(receipt, status)
                data = json.loads(status)
                self.assertFalse(data["active"])
                self.assertEqual(data["wait"]["action"], "resume")
                self.assertEqual(data["wait"]["task"], "objective")
                self.assertNotIn("continuation", data["tasks"]["objective"])
                self.assertIn("Waiting to resume", self.aura("status", "77").stdout)
                self.assertIn("waiting", self.aura("list").stdout)
            finally:
                self.assertEqual(self.aura("cancel", "77").returncode, 0)
            _, stderr = proc.communicate(timeout=6)
            self.assertIn("Wait cancelled", stderr)
            self.assertNotEqual(proc.returncode, 0)
        self.assertEqual((root / "state.json").read_bytes(), before)
        self.assertFalse((root / "wait.json").exists())
        # A terminated process can leave its metadata and lease file behind.
        (root / "wait.json").write_bytes(stale)
        (root / ("session-wait-" + data["wait"]["id"])).touch()
        self.assertIsNone(json.loads(self.aura("watch", "77", "--json").stdout)["wait"])
        self.assertNotEqual(self.aura("cancel", "77").returncode, 0)

    def test_watch_cancel_recover_then_resume_from_verified_patch(self):
        import time
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        reviewer = self.bin / "fixture-review"
        original = reviewer.read_text()
        # The Reviewer is a single blocking process. Cancellation must kill it.
        self.tool("fixture-review", "#!/bin/sh\ntouch \"$HOME/ready\"\nexec sleep 20\n")
        cmd = [self.source / "aura", "do", "private objective", "--epic", "77",
               "--hours", "1", "--allow", "result"]
        with subprocess.Popen(cmd, cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as proc:
            deadline = time.monotonic() + 10
            while not (self.root / "ready").exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(.025)
            self.assertTrue((self.root / "ready").exists())
            result = self.aura("status", "77", "--json")
            self.assertNotIn("private objective", result.stdout)
            self.assertNotIn(str(self.root), result.stdout)
            snapshot = json.loads(result.stdout)
            self.assertTrue(snapshot["active"])
            self.assertEqual(snapshot["tasks"]["objective"]["stage"], "independent_review")
            self.assertNotEqual(self.aura("recover", "77").returncode, 0)
            self.assertEqual(self.aura("cancel", "77").returncode, 0)
            _, stderr = proc.communicate(timeout=6)
            self.assertIn("cancelled", stderr)
            self.assertNotEqual(proc.returncode, 0)
        data = json.loads(self.aura("watch", "77", "--json").stdout)
        self.assertEqual(data["session"]["status"], "cancelled")
        self.assertFalse(data["active"])
        self.assertNotEqual(self.aura("cancel", "77").returncode, 0)
        self.assertEqual(self.aura("recover", "77").returncode, 0)
        self.tool("fixture-review", original)
        resume = self.aura("auto", "77", "--hours", "1")
        self.assertEqual(resume.returncode, 0, resume.stderr)
        latest = json.loads(self.aura("status", "77", "--json").stdout)
        self.assertEqual(latest["session"]["status"], "completed")
        self.assertEqual(latest["reviewer_usage"]["unknown_usage"], 1)
        self.assertEqual(latest["reviewer_usage"]["sessions"], 2)
        self.assertNotEqual(latest["session"]["id"], data["session"]["id"])
        self.assertEqual(latest["tasks"]["objective"]["attempts"], 1)
        self.assertEqual(latest["tasks"]["objective"]["state"], "integrated")

    def test_do_allocates_local_id_and_list_filters_projects_and_archives(self):
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        args = ["do", "private text", "--hours", "1", "--allow", "result", "--simple",
                "--title", "docs: update the result", "--slot", "2", "--tokens", "1234"]
        result = self.aura(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        listing = self.aura("list", "--json")
        self.assertNotIn("private text", listing.stdout)
        item, = json.loads(listing.stdout)["epics"]
        self.assertEqual(item["integrated"], 1)
        epic = str(item["epic"])
        self.assertIn("aura watch " + epic, result.stdout)
        state_dir = self.root / "state/aura"
        root = state_dir / digest(("workflow:owner/project:" + epic).encode())
        state = json.loads((root / "state.json").read_bytes())
        self.assertEqual(state["public_title"], "docs: update the result")
        self.assertEqual(state["tasks"]["objective"]["volume"], "test-2")
        self.assertEqual(state["tasks"]["objective"]["worker"], state["simple_operator"])
        self.assertEqual(state["limits"]["tokens_per_epic"], 1234)
        other = state_dir / digest(b"workflow:other/project:777")
        other.mkdir()
        (other / "state.json").write_text(json.dumps(dict(state, github="other/project", epic=777)))
        self.assertEqual(self.aura("archive", epic).returncode, 0)
        self.assertEqual(json.loads(self.aura("list", "--json").stdout)["epics"], [])

    def failed_login(self, *limits):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        self.tool("codex", """#!/bin/sh
cat >/dev/null
echo '{"type":"turn.failed","error":{"message":"HTTP 401: Unauthorized private-account"}}'
exit 1
""")
        r = self.aura("do", "private objective", "--epic", "77", "--allow", "result",
                      "--hours", "1", "--slot", "2", "--session-tokens", "500", *limits)
        self.assertNotEqual(r.returncode, 0)
        return self.root / "state/aura" / digest(b"workflow:owner/project:77")

    def test_scoped_login_retry_and_review_receipts(self):
        root = self.failed_login("--tokens", "500")
        state = root / "state.json"
        original = state.read_bytes()
        previous = root / json.loads(original)["tasks"]["objective"]["runs"][0]
        # An older runner had no category for this form of HTTP 401.
        report = previous / "result.json"
        data = json.loads(report.read_bytes())
        self.assertEqual(data.pop("provider_hint"), "authentication")
        report.write_text(json.dumps(data))
        old = {p: p.read_bytes() for p in previous.iterdir()}
        status = self.aura("status", "77")
        self.assertIn("aura login --slot 2", status.stdout)
        self.assertNotIn("private", status.stdout)
        self.assertNotEqual(self.aura("login", "--slot", "2").returncode, 0)
        self.tool("codex", """#!/bin/sh
cat >/dev/null
touch result
echo '{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":2}}'
""")
        retry = ["retry", "77", "objective", "--hours", ".5", "--session-tokens", "500"]
        self.assertIn("provider limit", self.aura(*retry, "--wait-minutes", "3").stderr)
        preview = self.aura(*retry)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        plan = json.loads(preview.stdout)
        self.assertTrue(plan["acknowledge_unknown"])
        self.assertIsNone(plan["reviewer"])
        self.assertNotIn("private", preview.stdout)
        confirm = ["--confirm", plan["receipt"]]
        self.assertNotEqual(self.aura(*retry, *confirm).returncode, 0)
        self.assertNotEqual(self.aura(*retry, "--accept-unknown", "--confirm", "other").returncode, 0)
        self.assertEqual(state.read_bytes(), original)
        result = self.aura(*retry, *confirm, "--accept-unknown")
        self.assertEqual(result.returncode, 0, result.stderr)
        after = json.loads(state.read_bytes())
        self.assertEqual(after["tasks"]["objective"]["state"], "review")
        self.assertFalse(after.get("review_sessions"))
        self.assertEqual(after["grants"][-1]["continuation"], plan)
        self.assertNotEqual(self.aura(*retry, *confirm, "--accept-unknown").returncode, 0)
        resume = ["resume", *retry[1:]]
        preview = self.aura(*resume)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        plan = json.loads(preview.stdout)
        self.assertIsNone(plan["operator"])
        receipt = ["--confirm", plan["receipt"]]
        self.assertNotEqual(self.aura(*resume, *receipt, "--draft").returncode, 0)
        self.assertNotEqual(self.aura(*resume, *receipt, "--correct-once").returncode, 0)
        self.assertEqual(json.loads(state.read_bytes()), after)
        result = self.aura(*resume, *receipt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.aura(*resume, *receipt).returncode, 0)
        final = json.loads(self.aura("status", "77", "--json").stdout)
        self.assertEqual(final["usage"]["attempts"], 2)
        self.assertEqual(final["reviewer_usage"]["sessions"], 1)
        self.assertEqual(final["session"]["usage"]["operators"], 0)
        self.assertEqual(final["tasks"]["objective"]["state"], "integrated")
        self.assertEqual(final["tasks"]["objective"]["repeat_usage"]["tokens"], 12)
        self.assertEqual(final["combined_usage"]["tokens"], 35)
        self.assertEqual(final["combined_usage"]["unknown_usage"], 1)
        self.assertIsNone(final["combined_usage"]["difference_from_initial"])
        for path, data in old.items():
            self.assertEqual(path.read_bytes(), data)

    def test_retry_cannot_clear_daily_limit_or_use_partial_output(self):
        (self.repo / ".aura/config.json").write_text(json.dumps({"limits": {"tokens_per_day": 250}}))
        root = self.failed_login()
        state = (root / "state.json").read_bytes()
        retry = ["retry", "77", "objective", "--hours", ".5", "--session-tokens", "200"]
        self.assertIn("day token threshold", self.aura(*retry).stderr)
        run = root / json.loads(state)["tasks"]["objective"]["runs"][0]
        (run / "worker-output.partial").write_bytes(b"unfinished")
        self.assertIn("without candidate output", self.aura(*retry).stderr)
        self.assertEqual((root / "state.json").read_bytes(), state)

    def test_single_issue_without_child_or_plan(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        self.tool("gh", """#!/bin/sh
test "$*" = "api --hostname github.com repos/owner/project/issues/42" || exit 99
echo '{"number":42,"id":14,"title":"Fix","body":"Add result","state":"open","updated_at":"original"}'
""")
        result = self.aura("plan", "42", "--single-issue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.aura("approve", "42", "issue").returncode, 0)
        self.assertEqual(self.aura("approve", "42", "issue", "--allow", "result").returncode, 0)
        cmd = ["auto", "42", "--hours", "1"]
        before = self.aura("status", "42", "--json").stdout
        preview = self.aura(*cmd, "--preview", "--session-tokens", "500", "--draft")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertNotIn("Add result", preview.stdout)
        summary = json.loads(preview.stdout)
        self.assertTrue(summary["draft"])
        self.assertEqual(summary["session_tokens"], 500)
        self.assertEqual(summary["tasks"]["issue"]["paths"], ["result"])
        self.assertEqual(before, self.aura("status", "42", "--json").stdout)
        gh = self.bin / "gh"
        original = gh.read_text()
        gh.write_text(original.replace("original", "changed"))
        self.assertNotEqual(self.aura(*cmd).returncode, 0)
        self.assertEqual(json.loads(self.aura("status", "42", "--json").stdout)["usage"]["attempts"], 0)
        gh.write_text(original)
        result = self.aura(*cmd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.aura("evidence", "42").returncode, 0)

    def test_profile_previews_local_work_and_refuses_impossible_corrections(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        config = self.repo / ".aura/config.json"
        args = ("do", "private objective", "--epic", "77", "--allow", "result",
                "--simple", "--profile", "standard", "--correct-once")
        self.tool("codex", '#!/bin/sh\ntouch "$HOME/unexpected"\nexit 1\n')
        for field in ("attempts_per_task", "attempts_per_epic", "attempts_per_day"):
            config.write_text(json.dumps({"limits": {field: 1}}))
            denied = self.aura(*args)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("attempt", denied.stderr)
        config.write_text(json.dumps({"limits": {"attempts_per_task": 2}}))
        result = self.aura(*args, "--draft", "--preview")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("private objective", result.stdout)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["hours"], .75)
        self.assertTrue(plan["draft"])
        self.assertIsNone(plan["session_tokens"])
        self.assertEqual(plan["role_limits"], dict(tasks=1, operator_attempts=2, review_sessions=2, corrections=1))
        self.assertFalse((self.root / "unexpected").exists())
        self.assertFalse(json.loads(self.aura("list", "--json").stdout)["epics"])

    def test_project_profile_batch_bounds_and_legacy_options(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        config = self.repo / ".aura/config.json"
        config.write_text(json.dumps({"profiles": {"team": dict(minutes=30, max_tasks=2, session_tokens=777)}}))
        task = dict(id="first", title="first", scope="private", acceptance="demo", verification="demo",
                    allowed_files=["result"])
        (self.repo / "batch.json").write_text(json.dumps([task, dict(task, id="second", allowed_files=["other"])]))
        args = ("auto", "--plan", "batch.json", "--allow", "result", "--allow", "other", "--preview")
        for flags in (("--profile", "quick"), ("--profile", "team", "--hours", "1"),
                      ("--profile", "team", "--session-tokens", "778"), ("--profile", "typo")):
            self.assertNotEqual(self.aura(*args, *flags).returncode, 0)
        preview = self.aura(*args, "--profile", "team")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        plan = json.loads(preview.stdout)
        self.assertEqual(plan["hours"], .5)
        self.assertEqual(plan["role_limits"]["tasks"], 2)
        self.assertEqual(plan["role_limits"]["corrections"], 0)
        self.assertEqual(plan["session_tokens"], 777)
        self.assertFalse(plan["draft"])
        self.assertEqual(json.loads(self.aura(*args, "--hours", "1").stdout)["hours"], 1)
        self.assertFalse(json.loads(self.aura("list", "--json").stdout)["epics"])

    def test_scoped_empty_patch_is_not_a_scope_violation_or_a_retry(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        (self.repo / ".aura/config.json").write_text(json.dumps({"limits": {"attempts_per_task": 1}}))
        self.tool("codex", """#!/bin/sh
cat >/dev/null
echo 'private diagnostic' >&2
echo '{"type":"turn.completed","usage":{"input_tokens":44990,"output_tokens":2}}'
""")
        result = self.aura("do", "fixture", "--epic", "77", "--profile", "quick", "--allow", "result")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no changes", result.stdout)
        self.assertNotIn("outside authorized scope", result.stdout)
        root = self.root / "state/aura" / digest(b"workflow:owner/project:77")
        state = json.loads((root / "state.json").read_bytes())
        task = state["tasks"]["objective"]
        run = root / task["runs"][0]
        self.assertEqual((run / "changes.patch").read_bytes(), b"")
        self.assertFalse((run / "verify.log").exists())
        self.assertFalse(state.get("review_sessions"))
        self.assertFalse(state.get("publication"))
        self.assertEqual(len(task["runs"]), 1)
        manifest = run / "result.json"
        report = json.loads(manifest.read_bytes())
        self.assertEqual(report["status"], "no_changes")
        self.assertEqual(report["patch_sha256"], digest(b""))
        for status in ("no_changes", "scope_blocked"):
            if status == "scope_blocked":
                report.update(status=status, stage="scope")
                manifest.write_text(json.dumps(report))
            original = manifest.read_bytes()
            data = json.loads(self.aura("status", "77", "--json").stdout)
            self.assertEqual(data["usage"]["tokens"], 44992)
            self.assertEqual(data["tasks"]["objective"]["last_result"], "no_changes")
            self.assertNotIn("continuation", data["tasks"]["objective"])
            text = self.aura("status", "77").stdout
            self.assertIn("aura doctor --full", text)
            self.assertNotIn("private diagnostic", text)
            self.assertEqual(manifest.read_bytes(), original)
        (run / "changes.patch").write_bytes(b"unexpected change")
        data = json.loads(self.aura("status", "77", "--json").stdout)
        self.assertEqual(data["tasks"]["objective"]["last_result"], "scope_blocked")

    def test_review_and_attempt_limits_are_independent(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        config = self.repo / ".aura/config.json"
        self.tool("codex", """#!/bin/sh
cat >/dev/null
touch result
echo '{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":2}}'
""")
        for epic, verdict, cap in (("71", "blocked", 1), ("72", "blocked", 2),
                                   ("73", "changes_requested", 1)):
            with self.subTest(verdict=verdict, cap=cap):
                config.write_text(json.dumps({"limits": {"attempts_per_task": cap}}))
                self.env["VERDICT_objective"] = verdict
                flags = ["--correct-once"] if cap == 2 else []
                result = self.aura("do", "fixture", "--epic", epic, "--profile", "quick",
                                   "--allow", "result", "--session-tokens", "1000", *flags)
                self.assertNotEqual(result.returncode, 0)
                status = self.aura("status", epic, "--json")
                data = json.loads(status.stdout)
                self.assertEqual(data["session"]["usage"]["tokens"], 35)
                task = data["tasks"]["objective"]
                self.assertEqual(task["verdict"], verdict)
                self.assertEqual(task["attempts"], 1)
                self.assertNotIn("continuation", task)
                self.assertEqual(task["next_action"], "human_decision" if verdict == "blocked"
                                 else "task_attempt_limit_reached")
                message = self.aura("status", epic).stdout
                self.assertEqual("Operator limit reached" in message, cap == 1)
                self.assertNotIn("aura correct", message)
                refused = self.aura("correct", epic, "objective", "--profile", "quick")
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("human decision" if verdict == "blocked" else "attempts_per_task=1",
                              refused.stderr)
                self.assertEqual(self.aura("status", epic, "--json").stdout, status.stdout)

    def test_correct_one_task_uses_prior_patch_and_preserves_receipts(self):
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        self.assertEqual(self.aura("install").returncode, 0)
        (self.repo / ".aura/config.json").write_text(json.dumps({"limits": {"attempts_per_task": 2}}))
        self.tool("codex", """#!/bin/sh
set -eu
cat > "$HOME/prompt"
if test -f ../previous.patch; then
    git apply ../previous.patch
    echo revised >> result
else
    echo original > result
fi
echo '{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":2}}'
""")
        self.env["VERDICT_objective"] = "changes_requested"
        result = self.aura("do", "private", "--epic", "77", "--profile", "quick", "--allow", "result",
                           "--session-tokens", "500")
        self.assertNotEqual(result.returncode, 0)
        root = self.root / "state/aura" / digest(b"workflow:owner/project:77")
        path = root / "state.json"
        saved = path.read_bytes()
        task = json.loads(saved)["tasks"]["objective"]
        original = root / task["runs"][0]
        evidence = {p: p.read_bytes() for p in original.iterdir()}
        args = ("correct", "77", "objective", "--profile", "standard")
        preview = self.aura(*args)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        plan = json.loads(preview.stdout)
        self.assertEqual(plan["session_tokens"], 500)
        self.assertEqual(plan["reference_sha256"], task["review"]["candidate"]["patch_sha256"])
        self.assertEqual(plan["operator_attempts"], 1)
        self.assertEqual(plan["review_sessions"], 1)
        self.assertFalse(plan["draft"])
        self.assertEqual(path.read_bytes(), saved)
        confirm = (*args, "--confirm", plan["receipt"])
        self.assertNotEqual(self.aura(*confirm, "--draft").returncode, 0)
        log = original / "verify.log"
        log.write_bytes(b"edited")
        self.assertNotEqual(self.aura(*confirm).returncode, 0)
        log.write_bytes(evidence[log])
        self.assertEqual(path.read_bytes(), saved)
        del self.env["VERDICT_objective"]
        result = self.aura(*confirm)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.aura(*confirm).returncode, 0)
        state = json.loads(path.read_bytes())
        updated = state["tasks"]["objective"]
        self.assertEqual(updated["state"], "integrated")
        self.assertEqual(updated["allowed_files"], task["allowed_files"])
        self.assertEqual(updated["reviews"][0], task["review"])
        self.assertEqual(updated["reviews"][1]["verdict"], "approved")
        self.assertEqual(updated["reuse"]["run"], task["runs"][0])
        self.assertEqual(len(state["attempts"]), 2)
        self.assertEqual(len(state["review_sessions"]), 2)
        self.assertIn("Fixture review", (self.root / "prompt").read_text())
        self.assertIn("+original\n+revised", (root / updated["runs"][1] / "changes.patch").read_text())
        self.assertEqual(self.aura("evidence", "77").returncode, 0)
        self.assertFalse(state.get("publication"))
        self.assertEqual(json.loads(self.aura("status", "77", "--json").stdout)["combined_usage"]["tokens"], 70)
        for file, data in evidence.items():
            self.assertEqual(file.read_bytes(), data)

    def test_invalid_do_does_not_leave_a_partial_plan(self):
        self.assertEqual(self.aura("install").returncode, 0)
        for option in (["--slot", "0"], ["--title", "one\ntwo"], ["--tokens", "0"]):
            result = self.aura("do", "private", "--hours", "1", "--allow", "result", *option)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(self.aura("list", "--json").stdout)["epics"], [])

    def test_status_distinguishes_login_and_model_errors_without_private_logs(self):
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        for role, message, category, epic in [
                ("operator", "refresh token expired", "authentication", "701"),
                ("reviewer", "model not supported", "model_access", "702")]:
            with self.subTest(role=role):
                self.tool("codex", "#!/bin/sh\ncat >/dev/null\ntouch result\n")
                self.tool("codex" if role == "operator" else "fixture-review",
                          f'#!/bin/sh\ncat >/dev/null\necho "ERROR: {message} private-identifier" >&2\nexit 1\n')
                result = self.aura("do", "private objective", "--epic", epic, "--hours", "1",
                                   "--allow", "result", "--correct-once")
                self.assertNotEqual(result.returncode, 0)
                data = self.aura("status", epic, "--json")
                self.assertEqual(data.returncode, 0, data.stderr)
                item = json.loads(data.stdout)["tasks"]["objective"]
                self.assertEqual(item[role + "_hint"], category)
                self.assertEqual(item["attempts"], 1)
                self.assertNotIn("private", data.stdout)
                self.assertNotIn("private", self.aura("status", epic).stdout)

    def test_local_batch_one_command_no_github_and_scoped_slots(self):
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        (self.repo / ".aura/verify.sh").write_text("test -f result || test -f extra\n")
        subprocess.run(["git", "commit", "-qam", "checks"], cwd=self.repo, check=True, env=self.env)
        self.tool("gh", '#!/bin/sh\ntouch "$HOME/github"\nexit 99\n')
        self.tool("codex", """#!/bin/sh
set -eu
read -r name
cat >/dev/null
if test "$name" = final; then cat result extra > final; else echo "$name" > "$name"; fi
""")
        task = dict(id="result", title="result", scope="private objective", acceptance="demo",
                    verification="demo", allowed_files=["result"])
        tasks = [task, dict(task, id="extra", title="extra", allowed_files=["extra"]),
                 dict(task, id="final", title="final", depends_on=["result", "extra"], allowed_files=["final"])]
        plan = self.root / "plan.json"
        plan.write_text(json.dumps(tasks))
        args = ["auto", "--plan", plan, "--hours", "1", "--jobs", "2", "--shared-review",
                "--allow", "result", "--allow", "extra", "--allow", "final", "--title", "Public"]
        result = self.aura(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("private", result.stdout)
        self.assertFalse((self.root / "github").exists())
        epic, = json.loads(self.aura("list", "--json").stdout)["epics"]
        self.assertEqual(epic["integrated"], 3)
        session = json.loads(self.aura("status", str(epic["epic"]), "--json").stdout)["session"]
        self.assertEqual(session["usage"], dict(operators=3, reviews=2, tokens=46,
                                               cached_input_tokens=10, unknown_usage=3))
        root = self.root / "state/aura" / digest(f"workflow:owner/project:{epic['epic']}".encode())
        state = json.loads((root / "state.json").read_bytes())
        self.assertEqual(state["public_title"], "Public")
        self.assertEqual(len(state["review_sessions"]), 2)
        receipt = self.aura("evidence", str(epic["epic"]))
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.assertEqual(receipt.stdout, self.aura("evidence", str(epic["epic"])).stdout)
        for private in ("owner/project", "private", "Public", "Fixture review", "test-1", str(root)):
            self.assertNotIn(private, receipt.stdout)
        entries = json.loads(receipt.stdout)["integrations"]
        self.assertEqual(len(entries), 3)
        parent = state["base"]
        for entry, task in zip(entries, state["tasks"].values()):
            self.assertEqual(parent, entry["parent"])
            self.assertEqual(entry["patch_sha256"], task["reviewed_patch"])
            self.assertEqual(entry["combined_log_sha256"], task["combined_log_sha256"])
            parent = entry["commit"]
        self.assertEqual(parent, state["head"])
        for actual, expected, slot in zip(state["tasks"].values(), tasks, [1, 2, 1]):
            self.assertEqual(actual["volume"], f"test-{slot}")
            self.assertEqual(actual["allowed_files"], expected["allowed_files"])
            self.assertEqual(actual["grant_required"], "objective")
        self.assertNotEqual(self.aura(*args, str(epic["epic"])).returncode, 0)
        self.assertEqual(self.aura("auto", str(epic["epic"]), "--hours", "1").returncode, 0)

    def test_local_batch_cannot_expand_cli_permission_or_select_credentials(self):
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        plan = self.root / "plan.json"
        task = dict(id="one", title="one", scope="demo", acceptance="demo",
                    verification="demo", allowed_files=["result"])
        args = ("auto", "--plan", plan, "--hours", "1")
        for override in (dict(allowed_files=["other"]), dict(allowed_files=[]), dict(issue=9),
                         dict(volume="other"), dict(draft=True), dict(depends_on=["missing"])):
            plan.write_text(json.dumps([dict(task, **override)]))
            self.assertNotEqual(self.aura(*args, "--allow", "result").returncode, 0)
        plan.write_text(json.dumps([task]))
        self.assertNotEqual(self.aura(*args).returncode, 0)
        self.assertNotEqual(self.aura(*args, "--allow", "result", "--jobs", "3").returncode, 0)
        self.assertEqual(json.loads(self.aura("list", "--json").stdout)["epics"], [])

    def test_local_update_is_exact_offline_and_reversible(self):
        lock = self.repo / ".aura/aura.lock"
        installed = self.aura("install")
        self.assertEqual(installed.returncode, 0, installed.stderr)
        original = lock.read_bytes()
        self.assertIn(json.loads(original)["commit"][:12], installed.stdout)
        helper = self.source / "skills/aura/commands.py"
        helper.write_text(helper.read_text() + "\n# development revision\n")
        subprocess.run(["git", "commit", "-qam", "test change"], check=True, env=self.env, cwd=self.source)
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.source,
                                           env=self.env, text=True).strip()
        for ref in ("HEAD", revision[:12], "0" * 40, "--help"):
            self.assertNotEqual(self.aura("update", "--local", ref).returncode, 0)
            self.assertEqual(lock.read_bytes(), original)
        updated = subprocess.run([self.source / "aura", "update", "--local", revision],
                                 cwd=self.repo, env=self.env, text=True, capture_output=True, umask=0o002)
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn(revision[:12], updated.stdout)
        local, = (self.root / "state/aura-projects").iterdir()
        self.assertEqual(local.stat().st_mode & 0o777, 0o700)
        self.assertEqual(local.parent.stat().st_mode & 0o777, 0o700)
        local.chmod(0o770)
        try:
            self.assertNotEqual(self.aura("background", "auto", "77", "--profile", "quick").returncode, 0)
            self.assertEqual(local.stat().st_mode & 0o777, 0o770)
        finally:
            local.chmod(0o700)
        self.assertEqual(json.loads(lock.read_bytes())["commit"], revision)
        self.assertEqual(self.aura("verify").returncode, 0)
        self.assertEqual(self.aura("update", "--local", revision).returncode, 0)
        self.assertEqual(self.aura("rollback").returncode, 0)
        self.assertEqual(lock.read_bytes(), original)

    def test_unmetered_operator_blocks_further_calls_under_session_threshold(self):
        self.assertEqual(self.aura("install").returncode, 0)
        subprocess.run(["git", "branch", "-M", "main"], cwd=self.repo, check=True, env=self.env)
        args = ("do", "private objective", "--hours", "1", "--epic", "77", "--allow", "result", "--session-tokens")
        self.assertNotEqual(self.aura(*args, "0").returncode, 0)
        self.assertNotEqual(self.aura(*args, "500").returncode, 0)
        status = json.loads(self.aura("status", "77", "--json").stdout)
        self.assertEqual(status["session"]["token_stop"], "missing_usage")
        self.assertEqual(status["session"]["token_threshold"], 500)
        self.assertEqual(status["reviewer_usage"]["sessions"], 0)
        self.assertEqual(status["tasks"]["objective"]["attempts"], 1)
        self.assertIn("missing usage", self.aura("status", "77").stdout)

    def install_project_policy(self, api="1"):
        self.project["adapter"] = "policy.py"
        (self.repo / ".aura/project.json").write_text(json.dumps(self.project))
        (self.repo / "policy.py").write_text("AUTONOMY_API = " + api + "\n" + """
import os
from pathlib import Path
import workflow

def prepare_host():
    os.environ["XDG_STATE_HOME"] = str(Path.home() / "project-state")

def event(name):
    with (Path.home() / "hooks").open("a") as out:
        print(name, file=out)
    if os.getenv("VETO") == name:
        raise ValueError("project veto")

class Project(workflow.Policy):
    name = "fixture-v1"

    def configure_operator(self):
        return workflow.OperatorOptions(read_only=True, isolated_codex="UNISOLATED" not in os.environ)

    def validate_issue(self, repo, number, title, body):
        assert number == 7
        event("issue")
        return os.getenv("ISSUE_REV", "original")

    def authorize_session(self, state, grant):
        event("session")
        assert grant["policy"] == self.name
        assert state["tasks"]["docs"]["allowed_files"] == ["result"]
        # The hook receives snapshots, so mutations cannot change the run.
        grant["paths"].clear()
        state["tasks"].clear()
        return {"true": True, "false": False, "integer": 1}.get(os.getenv("ALLOW"))

    def before_dispatch(self, state, key, task):
        event("dispatch")

    def validate_candidate(self, root, state, key, task, patch, approved_hash):
        event("candidate")

    def before_publish(self, state, approved_head):
        event("publish")

def run_aura(entry_dir, args):
    flags = list(args.options)
    if args.action == "plan":
        flags.extend(["--target", "main"])
    workflow.publication.verify_target = lambda *a: "fixture"
    workflow.publication.deliver = lambda *a: event("remote")
    return workflow.main(Project(), ["--github", "owner/project", "--epic", str(args.epic),
                                     args.action, *flags])
""")
        task = dict(id="docs", title="docs", scope="demo", acceptance="demo", verification="demo", issue=7)
        (self.repo / "plan.json").write_text(json.dumps([task]))
        self.assertEqual(self.aura("install").returncode, 0)

    def test_adapter_retry_requires_explicit_opt_in_and_rechecks_issue(self):
        self.install_project_policy()
        self.env["ALLOW"] = "true"
        self.assertIn("opt into single-issue", self.aura("plan", "7", "--single-issue").stderr)
        self.assertEqual(self.aura("plan", "71", "--tokens", "500").returncode, 0)
        self.assertEqual(self.aura("approve", "71", "docs", "--allow", "result").returncode, 0)
        self.tool("codex", "#!/bin/sh\ncat >/dev/null\necho 'ERROR: HTTP 401' >&2\nexit 1\n")
        flags = ["--hours", ".5", "--session-tokens", "200"]
        self.assertNotEqual(self.aura("auto", "71", *flags).returncode, 0)
        retry = ["retry", "71", "docs", *flags]
        self.assertIn("explicitly authorize", self.aura(*retry).stderr)
        adapter = self.repo / "policy.py"
        adapter.write_text(adapter.read_text().replace("    def before_dispatch", """
    def authorize_unmetered_retry(self, state, grant):
        assert grant["continuation"]["task"] == "docs"
        assert not grant["draft"] and not grant["correct_once"]
        return os.environ.get("RETRY") == "yes"

    def before_dispatch"""))
        self.assertEqual(self.aura("install").returncode, 0)
        self.assertIn("explicitly authorize", self.aura(*retry).stderr)
        self.env["RETRY"] = "yes"
        plan = self.aura(*retry)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        retry.extend(["--accept-unknown", "--confirm", json.loads(plan.stdout)["receipt"]])
        self.env["ISSUE_REV"] = "stale"
        self.assertIn("revision changed", self.aura(*retry).stderr)
        del self.env["ISSUE_REV"]
        self.env["ALLOW"] = "false"
        self.assertIn("declined", self.aura(*retry).stderr)
        self.env["ALLOW"] = "true"
        self.tool("codex", "#!/bin/sh\ncat >/dev/null\ntouch result\n")
        result = self.aura(*retry)
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(self.aura("status", "71", "--json").stdout)
        self.assertEqual(status["tasks"]["docs"]["state"], "review")
        self.assertEqual(status["usage"]["attempts"], 2)
        self.assertEqual(status["reviewer_usage"]["sessions"], 0)
        self.assertNotIn("remote", (self.root / "hooks").read_text())

    def test_login_targets_only_requested_slot_or_host(self):
        import os
        import preflight
        from runtime import claims
        with patch.dict(os.environ, self.env), patch("preflight.local_docker", return_value=["docker"]), \
                patch("preflight.image_id", return_value="pinned"), patch("preflight.subprocess.run") as run, \
                patch("preflight.check_slot") as slot, patch("preflight.check_reviewer") as host:
            with claims("volume:test-2"), self.assertRaisesRegex(ValueError, "claim"):
                preflight.renew_login(self.project, 2)
            run.assert_not_called()
            preflight.renew_login(self.project, 2)
            self.assertEqual(run.call_count, 2)
            flags = run.call_args.args[0]
            self.assertIn("type=volume,source=test-2,target=/codex-home,volume-nocopy", flags)
            self.assertEqual(flags[-3:], ["pinned", "login", "--device-auth"])
            slot.assert_called_once_with(["docker"], "pinned", "test-2")
            host.assert_not_called()
            preflight.renew_login(self.project, None)
            self.assertEqual(run.call_args.args[0], ["codex", "login", "--device-auth"])
            host.assert_called_once_with()

    def test_adapter_autonomy_requires_declared_api_and_existing_scoped_plan(self):
        auto = ("auto", "71", "--hours", "1", "--allow", "result")
        for version in ("None", "True", "2"):
            self.install_project_policy(version)
            denied = self.aura(*auto)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("no autonomous execution contract", denied.stderr)
        self.install_project_policy()
        for flags in (("do", "task", "--hours", "1", "--allow", "result"),
                      (*auto, "--plan", "plan.json")):
            self.assertIn("existing approved epic", self.aura(*flags).stderr)
        self.assertEqual(self.aura("plan", "71").returncode, 0)
        self.assertEqual(self.aura("approve", "71", "docs").returncode, 0)
        self.env["ALLOW"] = "true"
        self.assertIn("scoped approvals", self.aura(*auto).stderr)
        self.env["UNISOLATED"] = "1"
        self.assertEqual(self.aura("plan", "72").returncode, 0)
        self.assertEqual(self.aura("approve", "72", "docs", "--allow", "result").returncode, 0)
        self.assertIn("requires isolated Codex", self.aura("auto", "72", "--hours", "1").stderr)
        del self.env["UNISOLATED"]
        self.assertIn("Incompatible", self.aura("auto", "72", "--hours", "1").stderr)
        self.assertNotIn("session", (self.root / "hooks").read_text())

    def test_adapter_grant_vetoes_and_resume_use_the_same_policy(self):
        self.install_project_policy()
        self.assertEqual(self.aura("plan", "71").returncode, 0)
        self.assertEqual(self.aura("approve", "71", "docs", "--allow", "result").returncode, 0)
        auto = ("auto", "71", "--hours", "1", "--draft")
        def status():
            return json.loads(self.aura("status", "71", "--json").stdout)
        for permission in ("false", "integer", "missing"):
            self.env["ALLOW"] = permission
            self.assertIn("declined", self.aura(*auto).stderr)
            self.assertIsNone(status()["session"])
        self.env["ALLOW"] = "true"
        self.env["ISSUE_REV"] = "edited"
        self.assertNotEqual(self.aura(*auto).returncode, 0)
        self.assertEqual(status()["usage"]["attempts"], 0)
        del self.env["ISSUE_REV"]
        for veto, attempts, stage in (("dispatch", 0, "approved"), ("candidate", 1, "review"),
                                     ("publish", 1, "integrated")):
            self.env["VETO"] = veto
            result = self.aura(*auto)
            self.assertNotEqual(result.returncode, 0)
            data = status()
            self.assertEqual(data["usage"]["attempts"], attempts, result.stderr)
            self.assertEqual(data["tasks"]["docs"]["state"], stage, result.stderr)
            self.assertNotIn("remote", (self.root / "hooks").read_text())
        self.assertEqual(data["reviewer_usage"]["sessions"], 1)
        self.env["ALLOW"] = "false"
        self.assertIn("declined", self.aura(*auto).stderr)
        self.assertEqual(self.aura("evidence", "71").returncode, 0)
        self.assertNotIn("remote", (self.root / "hooks").read_text())

    def test_tagged_upgrade_and_rollback_without_network(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.source, env=self.env, text=True).strip()

        # Route the launcher's fixed upstream URL only to this fixture.
        upstream = self.root / "upstream.git"
        self.env["GIT_ALLOW_PROTOCOL"] = "file"
        git("clone", "--bare", "-q", ".", str(upstream))
        git("config", "url." + upstream.as_uri() + ".insteadOf", "https://github.com/Pios15/aura.git")
        version = json.loads((self.source / "plugin.json").read_bytes())["version"]
        release = git("rev-parse", "HEAD")
        git("-C", str(upstream), "tag", "v" + version, release)
        git("-C", str(upstream), "tag", "v99.0.0", release)
        metadata = self.source / "plugin.json"
        metadata.write_text(json.dumps(dict(json.loads(metadata.read_bytes()), version="0.6.0")))
        git("commit", "-qam", "alternate lock")
        self.assertEqual(self.aura("install").returncode, 0)
        lock = self.repo / ".aura/aura.lock"
        original = lock.read_bytes()
        mismatch = self.aura("update", "99.0.0")
        self.assertIn("differs from plugin version", mismatch.stderr)
        self.assertEqual(lock.read_bytes(), original)
        result = self.aura("update", version)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(lock.read_bytes())["commit"], release)
        self.assertEqual(self.aura("verify").returncode, 0)
        self.assertEqual(self.aura("rollback").returncode, 0)
        self.assertEqual(lock.read_bytes(), original)
