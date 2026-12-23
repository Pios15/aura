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
