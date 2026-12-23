from unittest import TestCase
from unittest.mock import patch, MagicMock

from test_runner import SRC
import autonomy
import scheduler


class SchedulerTests(TestCase):
    def test_wave_rechecks_prerequisites_and_volumes(self):
        def task(volume, *deps):
            return dict(volume=volume, depends=list(deps), state="approved")
        tasks = dict(a=task("slot1"), b=task("slot1"), c=task("slot2"),
                     d=task("slot3", "a"), e=task("slot4", "c"))
        waves = scheduler.waves(tasks, 4)
        self.assertEqual(next(waves), ["a", "c"])
        tasks["a"]["state"] = "failed"
        tasks["c"]["state"] = "integrated"
        self.assertEqual(next(waves), ["b", "e"])
        self.assertEqual(list(waves), [])

    def test_shared_reviews_group_only_unreviewed_same_base(self):
        tasks = {k: dict(state="review", run_base=base) for k, base in zip("abcd", "0101")}
        tasks["d"]["review"] = {"verdict": "blocked"}
        self.assertEqual(list(scheduler.review_groups(tasks, list(tasks), True)), [["a", "c"], ["b"]])
        self.assertEqual(list(scheduler.review_groups(tasks, list(tasks), False)), [["a"], ["b"], ["c"]])

    def test_cancel_terminates_every_running_child(self):
        processes = [MagicMock(), MagicMock()]
        for proc in processes:
            proc.__enter__.return_value = proc
            proc.poll.return_value = None
        processes[0].wait.side_effect = [autonomy.Cancelled(), 1]
        with patch("scheduler.subprocess.Popen", side_effect=processes), self.assertRaises(autonomy.Cancelled):
            scheduler.run_wave([["first"], ["second"]], (), lambda: None)
        for proc in processes:
            proc.terminate.assert_called_once_with()
