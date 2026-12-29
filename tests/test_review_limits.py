"""Reviewer usage limits: the agy reset delay is read, and a prolonged limit alerts without blocking the loop."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import engine  # noqa: E402
from common import use_config  # noqa: E402
from loop import review  # noqa: E402


class EngineRetry(unittest.TestCase):
    def test_retry_at_reads_the_agy_reset_delay(self):
        now = 1_700_000_000.0
        msg = ("error: Individual quota reached. Please upgrade your subscription to increase your limits. "
               "Resets in 45h54m2s.")
        self.assertEqual(engine.retry_at(msg, now=now), now + 45 * 3600 + 54 * 60 + 2 + engine.RESET_MARGIN)
        self.assertEqual(engine.retry_at("quota reached. Resets in 30 minutes", now=now),
                         now + 1800 + engine.RESET_MARGIN)
        self.assertEqual(engine.retry_at("HTTP 429 retry-after: 1700003600", now=now), 1700003600.0)
        self.assertIsNone(engine.retry_at("no delay here", now=now))

    def test_command_limit_carries_the_reset_time(self):
        msg = ("error: Individual quota reached. Please upgrade your subscription to increase your limits. "
               "Resets in 2h.")
        script = "import sys; sys.stderr.write(" + repr(msg) + "); sys.exit(1)"
        command = {"type": "command", "command": [sys.executable, "-c", script], "name": "agy:test"}
        before = time.time()
        with self.assertRaises(engine.EngineError) as caught:
            engine.ask(command, "", timeout=30)
        after = time.time()
        err = caught.exception
        self.assertTrue(err.limit)
        self.assertGreaterEqual(err.retry_at, before + 2 * 3600 + engine.RESET_MARGIN)
        self.assertLessEqual(err.retry_at, after + 2 * 3600 + engine.RESET_MARGIN)


class LimitAlert(unittest.TestCase):
    def test_repeated_short_limits_alert_after_two_hours_without_a_review(self):
        use_config(self, loop={})
        now = 1_700_000_000.0
        with mock.patch.object(review, "_notify") as notify:
            self.assertFalse(review.note_limit(now + 3600, "429 usage limit", waiting=10, now=now))
            self.assertEqual(notify.call_count, 0)
            later = now + 24 * 3600
            self.assertTrue(review.note_limit(later + 3600, "429 usage limit", waiting=10, now=later))
            self.assertEqual(notify.call_count, 1)
            self.assertFalse(review.note_limit(later + 3600, "429 usage limit", waiting=10, now=later + 60))
            self.assertEqual(notify.call_count, 1)


if __name__ == "__main__":
    unittest.main()
