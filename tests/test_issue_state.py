from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_runner import SRC
from issues import github, publish, reconcile, requests


class IssueStateTests(unittest.TestCase):
    def test_paginated_json_on_older_clients(self):
        with patch("issues.subprocess.run") as run:
            run.return_value.stdout = '[{"number":1}]\n[{"number":2}]\n'
            self.assertEqual(len(github("--paginate", "fixture")), 2)
            self.assertNotIn("--slurp", run.call_args.args[0])

    def test_identity_survives_marker_removal_and_subissue_retry(self):
        tasks = [dict(id="a", title="A", scope="S", acceptance="C", verification="V")]
        plan = list(requests("x/y", 1, tasks))
        issues = []
        links = []
        def api(*args, body=None):
            if args[-1].endswith("sub_issues"):
                if body:
                    links.append(body["sub_issue_id"])
                    return {}
                return [[i for i in issues if i["id"] in links]]
            if body:
                issues.append(dict(body, number=2, id=22, html_url="fixture"))
                return issues[-1]
            return [issues] if "--paginate" in args else {"number": 1}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            path = Path(tmp) / "journal"
            for _ in range(2):
                publish("x/y", 1, plan, api, path, True)
            self.assertEqual(links, [22])
            issues[0]["body"] = "Edited"
            with self.assertRaises(ValueError):
                publish("x/y", 1, plan, api, path, True)
            self.assertEqual(len(issues), 1)

    def test_pending_create_can_be_retried_or_adopted(self):
        plan = list(requests("x/y", 1, [dict(id="a", title="A", scope="S", acceptance="C",
                                              verification="V")]))
        marker, title, body = plan[0]
        issues = []
        def api(*args, body=None):
            if "--paginate" in args:
                return [issues]
            if body is not None:
                issue = dict(body, number=2, html_url="fixture")
                issues.append(issue)
                return issue
            return {"number": 1}

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            path = Path(tmp) / "journal"
            path.write_text(json.dumps({marker: None}))
            with self.assertRaises(ValueError):
                publish("x/y", 1, plan, api, path)
            reconcile("x/y", 1, "a", plan, path, None, api)
            publish("x/y", 1, plan, api, path)
            self.assertEqual(len(issues), 1)
            path.write_text(json.dumps({marker: None}))
            with self.assertRaises(ValueError):
                reconcile("x/y", 1, "a", plan, path, None, api)
            with self.assertRaises(ValueError):
                reconcile("x/y", 1, "a", plan, path, 3, api)
            self.assertEqual(json.loads(path.read_text()), {marker: None})
            reconcile("x/y", 1, "a", plan, path, 2, api)
            publish("x/y", 1, plan, api, path)
            self.assertEqual(len(issues), 1)
            self.assertEqual(json.loads(path.read_text()), {marker: 2})
