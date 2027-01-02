import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from loop import run as loop_run  # noqa: E402
from loop import state  # noqa: E402


class AutoRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "config.toml"
        self.cfg.write_text(
            '[output]\nruns_dir = "runs"\n'
            '[loop]\nerror_days = 3\nretry_cooldown_hours = 24\nretry_max_cycles = 3\nstatus_labels = true\n'
        )
        self.env = mock.patch.dict(os.environ, {
            "AGENT_LOOP_CONFIG": str(self.cfg),
            "AGENT_LOOP_HOME": self.tmp.name,
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        config.load.cache_clear()
        self.addCleanup(config.load.cache_clear)

    def test_cooldown_backoff_and_max_cycles(self):
        now = datetime.now()
        fresh = (now - timedelta(hours=2)).isoformat(timespec="minutes")
        old_25h = (now - timedelta(hours=25)).isoformat(timespec="minutes")
        old_50h = (now - timedelta(hours=50)).isoformat(timespec="minutes")

        # Within 24h cooldown -> not yet
        self.assertFalse(state.to_try({"status": "rejected", "when": fresh}))
        self.assertFalse(state.to_try({"status": "abandoned", "abandon_final": True, "when": fresh}))
        self.assertFalse(state.to_try({"status": "error", "days": 3, "when": fresh}))

        # Past 24h cooldown (cycle 0 -> 1) -> eligible
        self.assertTrue(state.to_try({"status": "rejected", "when": old_25h}))
        self.assertTrue(state.to_try({"status": "abandoned", "abandon_final": True, "when": old_25h}))
        self.assertTrue(state.to_try({"status": "error", "days": 3, "when": old_25h}))

        # Cycle 1 uses 48h backoff (24 * 2^1)
        self.assertFalse(state.to_try({"status": "rejected", "auto_retries": 1, "when": old_25h}))
        self.assertTrue(state.to_try({"status": "rejected", "auto_retries": 1, "when": old_50h}))

        # Exhausted max_cycles (3) or escalated -> stops
        self.assertFalse(state.to_try({"status": "rejected", "auto_retries": 3, "when": old_50h}))
        self.assertFalse(state.to_try({"status": "rejected", "auto_retries": 1, "escalated": True, "when": old_50h}))

        # Missing timestamp keeps legacy behavior (False)
        self.assertFalse(state.to_try({"status": "abandoned", "abandon_final": True}))
        self.assertFalse(state.to_try({"status": "error", "days": 3}))

    def test_reconcile_blocked_retires_archived_and_closed(self):
        state.save("o/arch#1", {"status": "error", "detail": "remote: This repository was archived so it is read-only."})
        state.save("o/app#2", {"status": "rejected", "when": "2026-12-01T10:00"})
        state.save("o/app#3", {"status": "abandoned", "abandon_final": True, "when": "2026-12-01T10:00"})

        logs = []
        with mock.patch("retry.sh", return_value=json.dumps([{"number": 3}])), \
             mock.patch("writes.issue_labels") as m_labels:
            retired = loop_run.reconcile_blocked({"o/app": {}}, logs.append, dry=False)

        self.assertEqual(len(retired), 2)
        st = state.load()
        self.assertEqual(st["o/arch#1"]["status"], "archived_repo")
        self.assertEqual(st["o/app#2"]["status"], "already_closed")
        self.assertEqual(st["o/app#3"]["status"], "abandoned")
        m_labels.assert_called_once_with("o/app", 2, remove=("agent-blocked", "agent-wip"))

    def test_handle_escalates_after_max_auto_retries(self):
        old = (datetime.now() - timedelta(hours=200)).isoformat(timespec="minutes")
        state.save("o/app#9", {"status": "rejected", "auto_retries": 2, "when": old, "reasons": ["still broken"]})

        e = {"repo": "o/app", "n": 9, "title": "Fix widget", "difficulty": 2}
        o = mock.Mock(dry=False)
        report = mock.Mock()
        with mock.patch("loop.fix.ticket", return_value={"status": "rejected", "reasons": ["test red"]}), \
             mock.patch("writes.issue_labels") as m_labels, \
             mock.patch("writes.allowed", return_value=True), \
             mock.patch("writes.issue_comment") as m_comment:
            r, _ = loop_run.handle({"o/app": {}}, e, o, report, continuous=True)

        self.assertEqual(r["auto_retries"], 3)
        self.assertTrue(r["escalated"])
        m_labels.assert_called_once_with("o/app", 9, add=("needs-human", "agent-blocked"), remove=("agent-wip",))
        m_comment.assert_called_once()
        self.assertIn("needs-human", m_comment.call_args[0][2])
        self.assertFalse(state.to_try(state.load()["o/app#9"]))

    def test_an_issue_from_someone_else_is_not_a_failure(self):
        """Never counted, never escalated on a public tracker; looked at again in case the owner labels it."""
        old = (datetime.now() - timedelta(hours=200)).isoformat(timespec="minutes")
        state.save("o/app#9", {"status": "rejected", "auto_retries": 2, "when": old, "reasons": ["by an older version"]})
        e = {"repo": "o/app", "n": 9, "title": "Fix widget", "difficulty": 2}
        issue = json.dumps({"title": "t", "body": "b", "state": "OPEN", "createdAt": "2027-01-02T07:59:17Z"})
        with mock.patch("retry.sh", return_value=issue), \
             mock.patch("loop.settings.public_issue_trusted", return_value=False), \
             mock.patch("writes.issue_labels") as m_labels, \
             mock.patch("writes.issue_comment") as m_comment:
            r, _ = loop_run.handle({"o/app": {"dir": self.tmp.name, "private": False}}, e, mock.Mock(dry=False),
                                   mock.Mock(), continuous=True)

        self.assertEqual(r["status"], "untrusted")
        self.assertNotIn("escalated", r)
        m_comment.assert_not_called()
        self.assertFalse([c for c in m_labels.call_args_list if "needs-human" in c.kwargs.get("add", ())])
        self.assertIsNone(state.next_retry_at(r))
        self.assertFalse(state.to_try(r))
        self.assertTrue(state.to_try({**r, "when": old}))


if __name__ == "__main__":
    unittest.main()
