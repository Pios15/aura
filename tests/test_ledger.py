import json
import os
from pathlib import Path
from unittest.mock import patch

from test_runner import Fixture
import ledger
from monitor import usage_summary
from runtime import save, state_dir


class LedgerTests(Fixture):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, self.env, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.epic = state_dir() / "epic"
        self.epic.mkdir()
        self.daily = state_dir() / "usage-2026-01-03.json"
        self.other = dict(result=str(self.root / "other.json"), cents=20)
        self.pending = [dict(result=str(self.epic / ("test-" + c * 32) / "result.json"), cents=30)
                        for c in ("a", "b")]
        self.state = dict(attempts=self.pending)
        save(self.epic / "state.json", self.state)

    def test_interrupted_before_or_after_daily_write(self):
        for written in (False, True):
            ledger.begin(self.epic, self.daily, self.pending)
            save(self.daily, [self.other] + (self.pending if written else []))
            ledger.recover(self.epic, {})
            ledger.recover(self.epic, {})
            self.assertEqual(json.loads(self.daily.read_bytes()), [self.other])
            self.assertFalse(Path(self.pending[0]["result"]).exists())

    def test_interrupted_after_epic_write_and_during_recovery(self):
        ledger.begin(self.epic, self.daily, self.pending)
        save(self.daily, self.pending)
        with patch("ledger.clear", side_effect=OSError("interruption")), self.assertRaises(OSError):
            ledger.recover(self.epic, self.state)
        ledger.recover(self.epic, self.state)
        self.assertEqual(json.loads(self.daily.read_bytes()), self.pending)
        usage = usage_summary(self.pending)
        self.assertEqual(usage["unknown_usage"], 0)
        self.assertEqual(usage["estimated_cents"], 60)
        self.assertEqual(usage["attempts"], 2)

    def test_never_refund_a_possible_launch(self):
        ledger.begin(self.epic, self.daily, self.pending)
        save(self.daily, self.pending)
        dest = Path(self.pending[0]["result"])
        dest.parent.mkdir()
        save(dest, dict(status="running"))
        with self.assertRaisesRegex(ValueError, "evidence"):
            ledger.recover(self.epic, {})
        self.assertEqual(json.loads(self.daily.read_bytes()), self.pending)

    def test_archive_replay_updates_all_days_and_preserves_others(self):
        previous = state_dir() / "usage-2026-01-02.json"
        save(previous, [self.pending[0]])
        save(self.daily, [self.pending[1], self.other])
        with patch("ledger.sync_directory", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            ledger.archive(self.epic)
        self.assertFalse(self.epic.exists())
        self.assertTrue(self.epic.with_suffix(".archive").exists())
        archived = ledger.archive(self.epic)
        self.assertFalse(self.epic.with_suffix(".archive").exists())
        entries = json.loads((archived / "state.json").read_bytes())["attempts"]
        self.assertTrue(all(Path(item["result"]).is_relative_to(archived) for item in entries))
        self.assertEqual(json.loads(previous.read_bytes()), entries[:1])
        self.assertEqual(json.loads(self.daily.read_bytes()), entries[1:] + [self.other])
