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

    def test_shared_review_requires_distinct_candidates_on_same_base(self):
        state = dict(tasks={key: dict(state="review", runs=[key], run_base="abc")
                            for key in ("one", "two")})
        ids = parse(["review", "8", "one", "two"]).task
        prompt, = review_options("review", self.root, state, ids)
        for key in ids:
            self.assertIn(str(self.root / key / "assignment.md"), prompt)
        self.assertIn("per assignment", prompt)
        with self.assertRaises(ValueError):
            review_options("review", self.root, state, ["one", "one"])
        for update in (dict(run_base="other"), dict(run_base="abc", state="failed")):
            state["tasks"]["two"].update(update)
            with self.assertRaises(ValueError):
                review_options("review", self.root, state, ids)
