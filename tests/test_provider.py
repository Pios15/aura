from pathlib import Path
import tempfile
import unittest

from test_runner import SRC
from codex_provider import operator_command, token_usage
from monitor import reviewer_usage
from reviews import Candidate, review


class StubProvider:
    NAME = "fixture"

    @staticmethod
    def structured_review(root, settings, session, prompt, schema, seconds, limit):
        return {key: dict(verdict="approved", findings="Checked", patch_sha256="hash")
                for key in schema["required"]}


class ProviderTests(unittest.TestCase):
    def test_incomplete_cache_data_preserves_metered_totals(self):
        import json
        from usage import cached_display, combined_usage, summarize
        known = dict(input_tokens=20, output_tokens=1, cached_input_tokens=5)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "usage"
            for value in ("absent", None, True, -1, 11, "3", 0):
                turn = dict(input_tokens=10, output_tokens=2)
                if value != "absent":
                    turn["cached_input_tokens"] = value
                with self.subTest(value=value):
                    log.write_text("".join(json.dumps(dict(type="turn.completed", usage=u)) + "\n"
                                           for u in (known, turn, known)))
                    result = token_usage(log)
                    expected = 10 if value == 0 else None
                    self.assertEqual(result, dict(input_tokens=50, output_tokens=4,
                                                  cached_input_tokens=expected))
                    summary = summarize([result])
                    self.assertEqual(summary, dict(tokens=54, cached_input_tokens=expected, unknown_usage=0))
                    self.assertEqual(cached_display(summary), "10" if value == 0 else "unknown")
                    combined = combined_usage({}, summarize([turn]), summarize([known, known]))
                    self.assertEqual(combined["cached_input_tokens"], expected)
                    self.assertEqual(combined["tokens"], 54)

    def test_cache_uncertainty_does_not_change_session_budget(self):
        from usage import check_session_budget
        state = dict(review_sessions=[dict(id="r", grant_id="g",
                                           usage=dict(input_tokens=10, output_tokens=2, cached_input_tokens=11))])
        grant = dict(id="g", session_tokens=13)
        check_session_budget(state, grant)
        grant["session_tokens"] = 12
        with self.assertRaisesRegex(ValueError, "threshold"):
            check_session_budget(state, grant)
        self.assertEqual(grant["token_stop"], "threshold_reached")

    def test_review_index_is_bounded_and_advisory(self):
        import json
        from reviews import evidence_index
        ref = Candidate("attempt", "head", "hash", "report", "assignment", None, "evidence")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / ref.run
            run.mkdir()
            inventory = run / "changed-files.json"
            (run / "worker.log").write_text("private conversation")
            self.assertNotIn("paths", evidence_index(root, ref))
            paths = [f"source/{n}.py" for n in range(20)]
            inventory.write_text(json.dumps(paths))
            index = evidence_index(root, ref)
            self.assertEqual(index["paths"], paths[:12])
            self.assertEqual(index["path_count"], 20)
            self.assertTrue(index["inventory_omitted"])
            self.assertNotIn("private conversation", json.dumps(index))
            for invalid in ("[", "{}", "x" * 70000):
                inventory.write_text(invalid)
                self.assertTrue(evidence_index(root, ref)["inventory_omitted"])
            inventory.write_text(json.dumps(["a" * 1000]))
            self.assertEqual(evidence_index(root, ref)["paths"], [])
            inventory.write_text(json.dumps(["misleading.py"]))
            from dataclasses import replace
            with self.assertRaisesRegex(ValueError, "Invalid review"):
                review(root, {"one": replace(ref, patch_sha256="changed")}, {}, 10, 1024, "s", StubProvider)

    def test_candidate_matching_stays_in_engine(self):
        ref = Candidate("attempt", "head", "hash", "report", "assignment", None, "evidence")
        result = review(SRC, {"one": ref}, {}, 10, 1024, "session", StubProvider)
        self.assertEqual(result["one"]["provider"], "fixture")
        changed = Candidate("attempt", "head", "changed", "report", "assignment", None, "evidence")
        with self.assertRaisesRegex(ValueError, "Invalid review"):
            review(SRC, {"one": changed}, {}, 10, 1024, "session", StubProvider)

    def test_usage_unknown_when_a_completed_turn_is_unmetered(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "usage"
            log.write_text('{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":5}}\n'
                           '{"type":"turn.completed","usage":null}\n')
            self.assertIsNone(token_usage(log))
        task = {"reviews": [{"session": "old"}]}
        self.assertEqual(reviewer_usage({"tasks": {"a": task, "b": task}})["unknown_usage"], 1)

    def test_operator_arguments_are_separate_from_shell(self):
        command = operator_command(None, isolated=True)
        self.assertEqual(command[0], "codex")
        self.assertEqual(command[-1], "-")
        self.assertIn("sandbox_workspace_write.network_access=false", command)
        self.assertIn("--ignore-rules", command)
        self.assertNotIn("--model", command)

    def test_only_diagnostic_messages_produce_advisory_categories(self):
        import json
        from codex_provider import failure_hint
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "provider"
            for message, hint in [("401 Unauthorized", "authentication"),
                                  ("The model is not supported", "model_access"),
                                  ("You hit your usage limit", "quota"),
                                  ("429 Too Many Requests", "rate_limit"),
                                  ("An unrelated failure", None)]:
                with self.subTest(message=message):
                    log.write_text(json.dumps(dict(type="turn.failed", error=dict(message=message))))
                    self.assertEqual(failure_hint(log), hint)
            log.write_text('{"type":"item.completed","message":"401 unauthorized"}\n'
                           'prompt mentions a usage limit\n')
            self.assertIsNone(failure_hint(log))
