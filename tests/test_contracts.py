"""Cross-version fixtures were produced by eaea917 and 60462fc."""
import json
from pathlib import Path
import subprocess

from test_runner import Fixture
from contracts import AttemptResult, Decision, read_result
from runtime import digest, save
from workflow import approval


class CompatibilityTests(Fixture):
    def flow(self, *args):
        return self.cli("workflow.py", "--github", "owner/project", "--epic", "8", *args)

    def restore(self, version):
        raw = (Path(__file__).parent / "fixtures" / f"approved-{version}.json").read_bytes()
        state = json.loads(raw)
        root = self.root / "state" / "aura" / digest(b"workflow:owner/project:8")
        root.parent.mkdir(mode=0o700, parents=True)
        root.mkdir(mode=0o700)
        repo = root / "objects.git"
        subprocess.run(["git", "clone", "-q", "--bare", self.repo, repo], check=True, env=self.env)
        head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"],
                                       env=self.env, text=True).strip()
        self.assertEqual(state["head"], head)
        save(root / "state.json", state)
        return root, state

    def check_legacy(self, version):
        root, state = self.restore(version)
        task = state["tasks"]["demo"]
        self.assertEqual(approval(state, task), task["approval"])
        for args in (("dispatch",), ("review", "demo")):
            result = self.flow(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
        current = json.loads((root / "state.json").read_bytes())
        self.assertEqual(current["tasks"]["demo"]["approval"], task["approval"])
        self.assertNotIn("schema_version", current)
        patch = current["tasks"]["demo"]["review"]["candidate"]["patch_sha256"]
        result = self.flow("accept", "demo", "--patch-sha256", patch)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_v050(self):
        self.check_legacy("0.5.0")

    def test_v060(self):
        self.check_legacy("0.6.0")

    def test_newer_unknown_state_refuses_mutation(self):
        root, state = self.restore("0.6.0")
        state["schema_version"] = 100
        path = root / "state.json"
        save(path, state)
        original = path.read_bytes()
        for args in (("dispatch",), ("recover",), ("archive",), ("review", "demo")):
            result = self.flow(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Unsupported workflow version", result.stderr)
            self.assertEqual(original, path.read_bytes())

    def test_only_confirmed_failed_create_can_retry(self):
        self.assertEqual(AttemptResult("container_start_failed", "operator_create", 125, False)
                         .decision(75, 1), Decision.RETRY)
        for stage, code, artifact in (("verification", 75, True), ("operator", 125, False),
                                      ("operator_create", 0, False), ("operator_create", 125, True),
                                      ("operator_create", None, False)):
            self.assertEqual(AttemptResult("container_start_failed", stage, code, artifact)
                             .decision(75, 1), Decision.FAIL)

    def test_reports_require_compatible_and_consistent_versions(self):
        for version in (1, 2, True, "1"):
            with self.assertRaises(ValueError):
                read_result(json.dumps(dict(schema_version=version, status="passed",
                                            stage="verification", exit_code=75)).encode())
        self.assertEqual(read_result(b'{"status":"passed"}')["status"], "passed")

    def test_interrupted_legacy_retry_needs_new_approval(self):
        root, state = self.restore("0.6.0")
        task = state["tasks"]["demo"]
        task.update(runs=["legacy-attempt"], run_base=state["base"])
        run = root / "legacy-attempt"
        run.mkdir()
        (run / "changes.patch").write_bytes(b"old")
        save(run / "result.json", dict(status="verification_failed", exit_code=125))
        save(root / "state.json", state)
        for args in (("dispatch", "--retries", "1"), ("auto", "--target", "main", "--hours", "1",
                                                        "--allow", "result")):
            result = self.flow(*args)
            self.assertNotEqual(result.returncode, 0)
            saved = json.loads((root / "state.json").read_bytes())
            self.assertEqual(saved["tasks"]["demo"]["runs"], ["legacy-attempt"])
            self.assertFalse(saved.get("attempts"))
        result = self.flow("approve", "demo", "--volume", "demo-vol", "--simple")
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = json.loads((root / "state.json").read_bytes())["tasks"]["demo"]
        self.assertNotEqual(updated["approval"], task["approval"])
        self.assertEqual(updated["approved_after"], "legacy-attempt")
        self.assertEqual(self.flow("dispatch").returncode, 0)
        self.assertEqual(json.loads(self.flow("status").stdout)["tasks"]["demo"]["state"], "review")
