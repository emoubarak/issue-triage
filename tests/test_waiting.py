import json
import unittest
from datetime import datetime, timedelta
from unittest import mock

from common import use_config

from loop import run as loop_run
from loop import state, waiting

NOON = datetime(2026, 1, 10, 12, 0)
OPEN = json.dumps([{"number": n} for n in range(1, 10)])
EASY = {"agent_ready": True, "difficulty": 2}
HARD = {"agent_ready": False, "difficulty": 5, "blockers": ["which format?"]}


class WaitingTest(unittest.TestCase):
    def setUp(self):
        use_config(self, loop={"retry_max_cycles": 3, "retry_cooldown_hours": 4, "error_days": 3})
        self.estimates = {("o/app", 1): HARD, ("o/app", 2): EASY, ("o/app", 3): EASY}
        for target, value in (("loop.state.estimates", lambda: self.estimates), ("retry.sh", lambda *a, **k: OPEN),
                              ("loop.settings.excluded", lambda repo: None),
                              ("loop.settings.hidden", lambda repo: False)):
            patch = mock.patch(target, value)
            patch.start()
            self.addCleanup(patch.stop)
        old = (NOON - timedelta(hours=1)).isoformat(timespec="minutes")
        state.save("o/app#1", {"status": "rejected", "when": old, "reasons": ["too big"]})
        state.save("o/app#2", {"status": "rejected", "when": old, "reasons": ["test red"]})   # will be retried
        state.save("o/app#3", {"status": "needs_go", "pr": "https://github.com/o/app/pull/7"})

    def test_collect_keeps_only_what_the_loop_will_not_move(self):
        items = waiting.collect({"o/app": {}})
        self.assertEqual([i[0] for i in items], ["o/app#1", "o/app#3"])
        self.assertIn("which format?", items[0][2])
        self.assertEqual(items[1][1], "https://github.com/o/app/pull/7")

    def test_sent_once_a_day_and_only_on_change(self):
        with mock.patch("loop.external.notify_telegram", return_value=True) as send:
            self.assertFalse(waiting.notify({"o/app": {}}, now=NOON.replace(hour=3)))
            self.assertTrue(waiting.notify({"o/app": {}}, now=NOON))
            state.save("o/app#2", {"status": "rejected", "escalated": True, "auto_retries": 3})
            self.assertFalse(waiting.notify({"o/app": {}}, now=NOON))                       # same day
            self.assertTrue(waiting.notify({"o/app": {}}, now=NOON + timedelta(days=1)))
            self.assertIn("NEW o/app#2", send.call_args[0][0])
            self.assertFalse(waiting.notify({"o/app": {}}, now=NOON + timedelta(days=2)))   # nothing changed
        self.assertEqual(send.call_count, 2)

    def test_unsent_message_is_tried_again(self):
        with mock.patch("loop.external.notify_telegram", return_value=False):
            self.assertFalse(waiting.notify({"o/app": {}}, now=NOON))
        with mock.patch("loop.external.notify_telegram", return_value=True):
            self.assertTrue(waiting.notify({"o/app": {}}, now=NOON))

    def test_no_message_when_github_does_not_answer(self):
        with mock.patch("retry.sh", side_effect=RuntimeError("502")), \
             mock.patch("loop.external.notify_telegram") as send:
            self.assertFalse(waiting.notify({"o/app": {}}, now=NOON))
        send.assert_not_called()

    def test_long_list_is_cut_with_a_count(self):
        items = [(f"o/app#{n}", "https://github.com/o/app/issues/1", "x" * 140) for n in range(60)]
        text = waiting.message(items, {"o/app#59"})
        self.assertLess(len(text), 3800)
        self.assertIn("NEW o/app#59", text)
        self.assertIn("more: issue-triage waiting", text)

    def test_retry_count_survives_a_pull_request(self):
        old = (datetime.now() - timedelta(hours=200)).isoformat(timespec="minutes")
        state.save("o/app#2", {"status": "rejected", "auto_retries": 1, "when": old})
        entry, o = {"repo": "o/app", "n": 2, "title": "t"}, mock.Mock(dry=False)
        with mock.patch("loop.fix.ticket", return_value={"status": "pr", "pr": "u"}):
            r, _ = loop_run.handle({"o/app": {}}, entry, o, mock.Mock(), continuous=True)
        self.assertEqual(r["auto_retries"], 2)

    def test_reconcile_hands_over_a_dropped_last_retry(self):
        state.save("o/app#2", {"status": "abandoned", "abandon_final": True, "auto_retries": 3})
        state.save("o/app#3", {"status": "merged"})       # no pull request to look up
        with mock.patch("loop.run._escalate_blocked",
                        side_effect=lambda repo, n, r, dry: r.update(escalated=True)) as hand_over:
            loop_run.reconcile_blocked({"o/app": {}}, lambda m: None)
            loop_run.reconcile_blocked({"o/app": {}}, lambda m: None)
        hand_over.assert_called_once()
        self.assertTrue(state.load()["o/app#2"]["escalated"])


if __name__ == "__main__":
    unittest.main()
