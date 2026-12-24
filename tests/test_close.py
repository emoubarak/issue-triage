"""Closing module: off by default, and the guards around each close. gh is replaced, nothing leaves the machine."""
import ast
import json
import os
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import common
import close
import config
import retry
import writes


class Close(unittest.TestCase):
    def setUp(self):
        common.use_config(self, close={"repos": ["acme/shop"]})
        self.runs = config.runs_dir()
        self.calls, self.said = [], []
        self.state, self.updated = "OPEN", "2000-01-01T00:00:00Z"
        patches = [mock.patch.object(retry, "sh", self.gh),
                   mock.patch.dict(os.environ, {}, clear=False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("ISSUE_TRIAGE_ALLOW_CLOSE", None)
        os.environ.pop("ISSUE_TRIAGE_ALLOW_COMMENT", None)

    def gh(self, cmd, cwd=None, check=False, attempts=4):
        if cmd[:3] == ["gh", "issue", "view"]:
            return json.dumps({"state": self.state, "updatedAt": self.updated, "title": "t"})
        self.calls.append(cmd[:4])
        return ""

    def triaged(self, n, closable=True, repo="acme_shop", day="2026-01-01", verdict="done", age=0):
        d = self.runs / f"{day}-{repo}"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{n}.json"
        f.write_text(json.dumps({"n": n, "closable": closable, "verdict": {"verdict": verdict, "close_score": 90}}))
        os.utime(f, (time.time() - age,) * 2)

    def run_close(self):
        return close.close_all(self.runs, self.said.append)

    def test_dry_run_by_default(self):
        self.triaged(1)
        self.assertEqual(self.run_close(), [])
        self.assertEqual(self.calls, [])
        self.assertIn("would close acme/shop#1", self.said[0])

    def test_gate_refuses_direct_writes(self):
        self.assertRaises(PermissionError, writes.close, "acme/shop", 1, True)
        self.assertRaises(PermissionError, writes.comment, "acme/shop", 1, "x")
        self.assertEqual(self.calls, [])

    def test_close_without_comment_flag(self):
        self.triaged(1)
        os.environ["ISSUE_TRIAGE_ALLOW_CLOSE"] = "1"
        self.assertEqual(self.run_close(), ["acme/shop#1"])
        self.assertEqual(self.calls, [["gh", "issue", "close", "1"]])

    def test_comment_then_close_once(self):
        self.triaged(1)
        os.environ.update(ISSUE_TRIAGE_ALLOW_CLOSE="1", ISSUE_TRIAGE_ALLOW_COMMENT="1")
        self.run_close()
        self.assertEqual([c[2] for c in self.calls], ["comment", "close"])
        self.calls.clear()
        self.assertEqual(self.run_close(), [])          # reopened by hand: never closed again
        self.assertEqual(self.calls, [])

    def test_guards(self):
        os.environ["ISSUE_TRIAGE_ALLOW_CLOSE"] = "1"
        self.triaged(1, age=100)
        self.triaged(1, closable=False, day="2026-01-02")   # newer triage says no
        self.triaged(2, repo="acme_unlisted")
        self.assertEqual(self.run_close(), [])
        self.triaged(3)
        self.updated = datetime.now(timezone.utc).replace(year=2100).isoformat()
        self.assertEqual(self.run_close(), [])              # updated after the triage
        self.updated, self.state = "2000-01-01T00:00:00Z", "CLOSED"
        self.assertEqual(self.run_close(), [])
        self.assertEqual(self.calls, [])


class OnlyOneWriter(unittest.TestCase):
    """Every gh or git command written as a list, on one line or several, is read from the syntax tree."""

    def test_no_github_write_outside_the_gate(self):
        verbs = {"comment", "close", "merge", "create", "edit", "push", "delete", "reopen"}
        files = [f for f in common.ROOT.rglob("*.py") if f.relative_to(common.ROOT).parts[0] not in ("tests", "bin")]
        self.assertIn(common.ROOT / "loop" / "review.py", files)
        for f in files:
            if f == common.ROOT / "writes.py":
                continue
            for node in ast.walk(ast.parse(f.read_text())):
                if isinstance(node, ast.List):
                    values = node.elts
                elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("git", "gh"):
                    values = [ast.Constant("git"), *node.args]
                else:
                    continue
                words = [e.value for e in values if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                if words and words[0] in ("gh", "git"):
                    self.assertFalse(verbs & set(words), f"{f.name}:{node.lineno}: {words}")


if __name__ == "__main__":
    unittest.main()
