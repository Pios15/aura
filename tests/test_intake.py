import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/aura"))
from issues import publish, requests


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.task = dict(id="fixture", title="Add fixture", scope="Use a local file",
                         acceptance="Fixture parses", verification="Run parser tests")

    def test_bad_dependency_prevents_publication(self):
        with self.assertRaises(ValueError):
            list(requests("owner/project", 8, [self.task, dict(self.task, id="second",
                                                               depends_on=["unknown"])]))

    def test_retry_after_interrupted_publication(self):
        issues = []
        plan = list(requests("owner/project", 8, [self.task, dict(self.task, id="second")]))
        def api(*args, body=None):
            if body is not None:
                issue = dict(body, number=len(issues) + 1, html_url="example")
                issues.append(issue)
                return issue
            return [issues] if "--paginate" in args else {"number": 8}
        publish("owner/project", 8, plan[:1], api)
        publish("owner/project", 8, plan, api)
        self.assertEqual(len(issues), 2)
        issues[0]["title"] = "Human edit"
        with self.assertRaises(ValueError):
            publish("owner/project", 8, plan, api)
