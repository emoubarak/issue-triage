import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from loop import ci_watch  # noqa: E402


class CiWatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "config.toml"
        self.cfg.write_text('[output]\nruns_dir = "runs"\n[loop]\nci_watch = true\n')
        self.env = mock.patch.dict(os.environ, {
            "ISSUE_TRIAGE_CONFIG": str(self.cfg),
            "ISSUE_TRIAGE_HOME": self.tmp.name,
            "ISSUE_TRIAGE_ALLOW_PR": "1",
            "ISSUE_TRIAGE_ALLOW_CLOSE": "1",
            "ISSUE_TRIAGE_ALLOW_COMMENT": "1",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        config.load.cache_clear()
        self.addCleanup(config.load.cache_clear)

    def test_opens_issue_on_failed_workflow_and_deduplicates(self):
        runs = [{
            "databaseId": 999, "workflowName": "tests", "status": "completed",
            "conclusion": "failure", "headSha": "abcdef1234567",
            "url": "https://github.com/o/app/actions/runs/999", "createdAt": "2026-12-27T12:00:00Z",
        }]
        store = {}
        with mock.patch("loop.ci_watch._latest_workflows", return_value={"tests": runs[0]}), \
             mock.patch("loop.ci_watch._existing_ci_issue", return_value=None), \
             mock.patch("loop.ci_watch._failed_log_tail", return_value="AssertionError: boom"), \
             mock.patch("writes.issue_create", return_value="https://github.com/o/app/issues/42") as m_create:
            acts = ci_watch.check_repo("o/app", {}, store, dry=False)
            self.assertEqual(acts, ["opened o/app#42 (tests abcdef1)"])
            self.assertEqual(store["o/app::tests"]["issue"], 42)
            self.assertIn("AssertionError: boom", m_create.call_args[0][2])

            # Second pass on same SHA -> no duplicate
            acts2 = ci_watch.check_repo("o/app", {}, store, dry=False)
            self.assertEqual(acts2, [])
            self.assertEqual(m_create.call_count, 1)

    def test_closes_issue_when_workflow_recovers(self):
        store = {"o/app::tests": {"sha": "abcdef1234567", "workflow": "tests", "run_id": 999, "issue": 42}}
        green_run = {
            "databaseId": 1000, "workflowName": "tests", "status": "completed",
            "conclusion": "success", "headSha": "9999999abcdef",
            "url": "https://github.com/o/app/actions/runs/1000", "createdAt": "2026-12-27T13:00:00Z",
        }
        with mock.patch("loop.ci_watch._latest_workflows", return_value={"tests": green_run}), \
             mock.patch("loop.ci_watch._issue_is_open", return_value=True), \
             mock.patch("writes.issue_comment") as m_comment, \
             mock.patch("writes.issue_close") as m_close:
            acts = ci_watch.check_repo("o/app", {}, store, dry=False)
        self.assertEqual(acts, ["closed o/app#42 (tests green)"])
        self.assertNotIn("o/app::tests", store)
        m_comment.assert_called_once()
        m_close.assert_called_once_with("o/app", 42, completed=True)

    def test_ignores_in_progress_workflow(self):
        store = {"o/app::tests": {"sha": "abcdef1234567", "workflow": "tests", "run_id": 999, "issue": 42}}
        with mock.patch("loop.ci_watch._latest_workflows", return_value={"tests": None}), \
             mock.patch("writes.issue_close") as m_close:
            acts = ci_watch.check_repo("o/app", {}, store, dry=False)
        self.assertEqual(acts, [])
        self.assertIn("o/app::tests", store)
        m_close.assert_not_called()

    def test_latest_workflows_parses_gh_output(self):
        payload = json.dumps([
            {"databaseId": 2, "workflowName": "tests", "status": "in_progress", "conclusion": "", "headSha": "bbb"},
            {"databaseId": 1, "workflowName": "tests", "status": "completed", "conclusion": "failure", "headSha": "aaa"},
            {"databaseId": 3, "workflowName": "lint", "status": "completed", "conclusion": "success", "headSha": "bbb"},
        ])
        with mock.patch("retry.sh", return_value=payload):
            latest = ci_watch._latest_workflows("o/app", "main")
        self.assertIsNone(latest["tests"])
        self.assertEqual(latest["lint"]["conclusion"], "success")


if __name__ == "__main__":
    unittest.main()
