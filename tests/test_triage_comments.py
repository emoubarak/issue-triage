"""A comment quoting a pull request closed without merge must not look like code present in the main branch."""
import unittest
from unittest import mock

import common  # noqa: F401  (sets the test configuration and the import path)
import triage

COMMENT = {"body": "Follow-up: the loop closed https://github.com/acme/shop/pull/29. Reasons:\n"
                    "- pr/index.html:1202 adds padding-bottom:16px to .fbody"}


class CommentAnnotation(unittest.TestCase):
    def test_closed_unmerged_pr_is_flagged(self):
        with mock.patch.object(triage, "gh_json", return_value={"state": "CLOSED", "mergedAt": None}) as gh:
            body = triage.annotated_comment(COMMENT)
        self.assertIn("closed WITHOUT being merged", body)
        self.assertIn("NOT in the main branch", body)
        gh.assert_called_once_with(["gh", "pr", "view", "29", "--repo", "acme/shop", "--json", "state,mergedAt"])

    def test_merged_or_open_pr_is_not_flagged(self):
        for state in ({"state": "MERGED", "mergedAt": "2026-12-29T05:00:00Z"}, {"state": "OPEN", "mergedAt": None}):
            with mock.patch.object(triage, "gh_json", return_value=state):
                self.assertNotIn("Script note", triage.annotated_comment(COMMENT))

    def test_unreadable_pr_state_is_not_flagged(self):
        with mock.patch.object(triage, "gh_json", side_effect=RuntimeError("rate limited")):
            self.assertNotIn("Script note", triage.annotated_comment(COMMENT))

    def test_cache_avoids_asking_twice(self):
        cache = {}
        with mock.patch.object(triage, "gh_json", return_value={"state": "CLOSED", "mergedAt": None}) as gh:
            triage.annotated_comment(COMMENT, cache)
            triage.annotated_comment(COMMENT, cache)
        gh.assert_called_once()


if __name__ == "__main__":
    unittest.main()
