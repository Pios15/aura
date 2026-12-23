import json
from pathlib import Path

from test_runner import Fixture, SRC
from runtime import project_config


class ConfigTests(Fixture):
    def configure(self, **sections):
        (self.repo / ".aura/config.json").write_text(json.dumps(sections))

    def test_example_matches_defaults_and_invalid_values_fail_closed(self):
        self.assertEqual(project_config(self.repo), json.loads((SRC / "config.example.json").read_text()))
        for invalid in ({"operator": {"effort": "high"}}, {"reviewer": {"model": "--help"}},
                        {"dispatch": {"jobs": False}}, {"dispatch": {"retries": -1}}, {"dispatch": {"retries": 6}},
                        {"verification": {"network": "host"}}, {"verification": {"network": False}},
                        {"operator": {"reasoning_effort": "unknown"}}):
            with self.subTest(invalid=invalid):
                self.configure(**invalid)
                self.assertNotEqual(self.worker().returncode, 0)
                self.assertFalse((self.root / "out").exists())

    def test_roles_and_partial_cli_override(self):
        self.configure(coordinator={"model": "planner"}, reviewer={"reasoning_effort": "medium"},
                       operator={"model": "worker", "reasoning_effort": "low"})
        self.tool("codex", '#!/bin/sh\necho "$@" > "$HOME/flags"\ntouch result\n')
        for role, expected in (("coordinator", 'planner -c model_reasoning_effort="high"'),
                               ("reviewer", 'gpt-6.3-astra -c model_reasoning_effort="medium"')):
            result = self.cli("session.py", role, "fixture")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, (self.root / "flags").read_text())
        result = self.worker("--reasoning-effort", "high")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('worker -c model_reasoning_effort="high"', (self.root / "flags").read_text())

    def test_plan_pins_project_settings(self):
        self.configure(operator={"model": "pinned"}, dispatch={"jobs": 1, "retries": 1},
                       verification={"network": "none"})
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([dict(id="a", title="A", scope="S", acceptance="C", verification="V")]))

        def flow(*args):
            result = self.cli("workflow.py", "--github", "owner/project", "--epic", "1", *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

        root = Path(flow("plan", "--target", "main", "--image", "fixture", "--plan", plan))
        flow("approve", "a", "--volume", "volume1")
        self.configure(operator={"model": "changed"}, dispatch={"jobs": 4})
        flow("dispatch")
        state = json.loads(flow("status"))
        self.assertEqual(state["dispatch"], {"jobs": 1, "retries": 1})
        run = root / state["tasks"]["a"]["runs"][0]
        report = json.loads((run / "result.json").read_text())
        self.assertEqual(report["requested_worker"]["model"], "pinned")
        self.assertEqual(report["verification_network"], "none")
        flow("review", "a")
        flow("accept", "a", "--patch-sha256", report["patch_sha256"])
        self.assertEqual(json.loads(flow("evidence"))["verification_network"], "none")

    def test_inherited_worker_ignores_new_defaults_and_rejects_conflicts(self):
        self.configure(operator={"model": "new-default"})
        result = self.worker("--inherit-worker-config", "--model", "conflict")
        self.assertEqual(result.returncode, 2)
        self.tool("codex", '#!/bin/sh\necho "$@" > "$HOME/flags"\ntouch result\n')
        result = self.worker("--inherit-worker-config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--model", (self.root / "flags").read_text())
        self.assertNotIn("model_reasoning_effort", (self.root / "flags").read_text())

    def test_network_is_limited_only_for_verification(self):
        from test_runner import DOCKER
        self.configure(verification={"network": "none"})
        self.tool("docker", DOCKER.replace('shift 2', 'shift 2\necho "$*" >> "$HOME/docker-calls"'))
        self.assertNotEqual(self.worker("--verification-network", "default").returncode, 0)
        result = self.worker()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = (self.root / "docker-calls").read_text().splitlines()
        operator, = [line for line in commands if line.startswith("create ")]
        verifier, = [line for line in commands if line.startswith("run ")]
        self.assertNotIn("--network=none", operator)
        self.assertIn("--network=none", verifier)
        self.assertNotIn("fixture-vol", verifier)
