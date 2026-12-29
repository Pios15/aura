import json
import os
from pathlib import Path
from unittest.mock import patch

from test_runner import Fixture
from workflow import Policy, OperatorOptions, check_budget, reserve_wave, publish, runner
from runtime import LIMIT_DEFAULTS, project_config
from run import token_usage


class PolicyTests(Fixture):
    def test_wave_is_reserved_once_across_epics_and_retries(self):
        limits = dict(LIMIT_DEFAULTS, attempts_per_task=1, attempts_per_day=2,
                      attempt_cost_cents=25, epic_budget_cents=50)
        task = dict(issue=None, runs=[])
        state = dict(limits=limits)
        with patch.dict(os.environ, self.env):
            queue = [("one", task), ("two", task)]
            reserve_wave(self.root, state, queue, Policy())
            with self.assertRaisesRegex(ValueError, "day attempt"):
                reserve_wave(self.root, dict(limits=limits), queue, Policy())
            with self.assertRaisesRegex(ValueError, "estimated cost"):
                reserve_wave(self.root, state, queue, Policy())
            task["runs"].append("failed")
            with self.assertRaisesRegex(ValueError, "Attempt limit"):
                reserve_wave(self.root, state, queue, Policy())
            self.assertEqual(len(state["attempts"]), 2)

    def test_vetoes_precede_reservation_and_publication(self):
        class Block(Policy):
            def before_dispatch(self, state, key, task):
                raise ValueError("blocked dispatch")

            def before_publish(self, state, approved_head):
                raise ValueError("blocked publication")

        task = dict(issue=None, state="integrated")
        state = dict(github="owner/project", epic=1, target="main", tasks={"one": task},
                     base="a" * 40, head="b" * 40)
        with self.assertRaisesRegex(ValueError, "blocked dispatch"):
            reserve_wave(self.root, state, [("one", task)], Block())
        self.assertNotIn("attempts", state)
        with patch("workflow.git", return_value=(state["base"] + " refs/heads/main").encode()) as git:
            with self.assertRaisesRegex(ValueError, "blocked publication"):
                publish(self.root, state, state["head"], Block())
            self.assertEqual(git.call_count, 1)
        self.assertNotIn("publication", state)

    def test_metering_and_missing_usage(self):
        log = self.root / "worker.log"
        log.write_text('diagnostic\n' + json.dumps(dict(type="turn.completed", usage=dict(
            input_tokens=8, cached_input_tokens=4, output_tokens=2))) + '\n')
        usage = token_usage(log)
        self.assertEqual(usage["cached_input_tokens"], 4)
        report = self.root / "result.json"
        attempts = [dict(result=str(report), cents=0)]
        limits = dict(LIMIT_DEFAULTS, tokens_per_epic=10)
        with self.assertRaisesRegex(ValueError, "usage unavailable"):
            check_budget(limits, "epic", attempts, 1)
        report.write_text(json.dumps(dict(usage=usage)))
        with self.assertRaisesRegex(ValueError, "token threshold"):
            check_budget(limits, "epic", attempts, 1)
        check_budget(dict(limits, tokens_per_epic=11), "epic", attempts, 1)

    def test_unknown_acknowledgement_is_exact_and_preserves_known_limits(self):
        limits = dict(LIMIT_DEFAULTS, tokens_per_epic=10, tokens_per_day=10)
        attempts = [dict(result=str(self.root / name / "result.json"), cents=0)
                    for name in ("failed", "other")]
        check_budget(limits, "epic", attempts[:1], 1, acknowledged_run="failed")
        for period, items in (("epic", attempts), ("epic", attempts[1:]), ("day", attempts[:1])):
            with self.assertRaisesRegex(ValueError, "usage unavailable"):
                check_budget(limits, period, items, 1, acknowledged_run="failed")
        report = Path(attempts[1]["result"])
        report.parent.mkdir()
        report.write_text(json.dumps(dict(usage=dict(input_tokens=10, output_tokens=0))))
        with self.assertRaisesRegex(ValueError, "threshold reached"):
            check_budget(limits, "epic", attempts, 1, acknowledged_run="failed")

    def test_limits_and_operator_only_options(self):
        config = self.repo / ".aura/config.json"
        for invalid in (dict(stage_seconds=0), dict(tokens_per_day=True), dict(daily_budget_cents=5)):
            config.write_text(json.dumps(dict(limits=invalid)))
            with self.assertRaises(ValueError):
                project_config(self.repo)
        state = dict(base="base", image="image", limits=dict(LIMIT_DEFAULTS, stage_seconds=27),
                     operator_flags=OperatorOptions(read_only=True, isolated_codex=True).flags())
        work = runner(self.root, state, "base", "--task", "file")
        self.assertIn("--isolated-codex", work)
        self.assertIn("27", work)
        self.assertNotIn("--isolated-codex", runner(self.root, state, "base", "--verify-patch", "patch"))
