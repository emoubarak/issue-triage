"""The only place that writes to GitHub.

Every write is off unless its own environment variable is set to 1:

    ISSUE_TRIAGE_ALLOW_COMMENT=1    post a comment on an issue
    ISSUE_TRIAGE_ALLOW_CLOSE=1      close an issue
"""
import os

import retry


def allowed(action):
    return os.environ.get(f"ISSUE_TRIAGE_ALLOW_{action.upper()}") == "1"


def _require(action):
    if not allowed(action):
        raise PermissionError(f"GitHub write '{action}' is off (ISSUE_TRIAGE_ALLOW_{action.upper()} is not 1)")


def comment(repo, n, body):
    _require("comment")
    retry.sh(["gh", "issue", "comment", str(n), "--repo", repo, "--body", body], check=True, attempts=1)


def close(repo, n, completed):
    _require("close")
    retry.sh(["gh", "issue", "close", str(n), "--repo", repo, "--reason", "completed" if completed else "not planned"],
             check=True)
