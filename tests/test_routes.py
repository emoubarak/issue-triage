"""Cross-repo routing ([routes]): hub issues triaged, fixed and closed against target repositories safely."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import triage  # noqa: E402
from loop import fix, review, state  # noqa: E402


class RoutesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "config.toml"
        self.cfg.write_text(
            '[output]\nruns_dir = "runs"\n'
            '[routes."org/hub"]\n'
            'tool-a = "pub/tool-a"\n'
            '[loop]\nstatus_labels = true\n'
        )
        self.env = mock.patch.dict(os.environ, {
            "ISSUE_TRIAGE_CONFIG": str(self.cfg),
            "ISSUE_TRIAGE_HOME": self.tmp.name,
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        config.load.cache_clear()
        self.addCleanup(config.load.cache_clear)

    def test_route_target_matches_labels_case_insensitively(self):
        self.assertEqual(config.route_target("org/hub", [{"name": "Tool-A"}]), "pub/tool-a")
        self.assertEqual(config.route_target("ORG/HUB", ["bug", "tool-a"]), "pub/tool-a")
        self.assertEqual(config.route_target("org/hub", ["unrelated"]), "org/hub")
        self.assertEqual(config.route_target("other/repo", ["tool-a"]), "other/repo")

    def test_clone_path_finds_unique_clone_under_another_owner_folder(self):
        clones = Path(self.tmp.name) / "clones"
        (clones / "old-owner" / "tool-a").mkdir(parents=True)
        (clones / "other" / "shared-name").mkdir(parents=True)
        (clones / "another" / "shared-name").mkdir(parents=True)
        self.cfg.write_text(f'[clones]\nroot = "{clones}"\n[output]\nruns_dir = "runs"\n')
        config.load.cache_clear()
        self.assertEqual(config.clone_path("new-owner/tool-a"), str(clones / "old-owner" / "tool-a"))
        # Ambiguous name under several owners: keep the conventional path, never guess.
        self.assertEqual(config.clone_path("new-owner/shared-name"), str(clones / "new-owner" / "shared-name"))

    def test_incremental_retriages_when_route_target_changes(self):
        prev = {"verdict": {"verdict": "not_started"}, "head": "abc", "updated_at": "2026-12-20T00:00:00Z"}
        # Previously triaged against org/hub (no code_repo recorded), now routed to pub/tool-a -> must re-triage
        self.assertFalse(triage.is_unchanged(prev, 1000, True, "abc", 900, "2026-12-20T00:00:00Z",
                                             code_repo="pub/tool-a", repo="org/hub"))
        prev_routed = {**prev, "code_repo": "pub/tool-a"}
        self.assertTrue(triage.is_unchanged(prev_routed, 1000, True, "abc", 900, "2026-12-20T00:00:00Z",
                                            code_repo="pub/tool-a", repo="org/hub"))

    def test_candidates_require_target_repo_in_loop(self):
        runs = config.runs_dir()
        runs.mkdir(parents=True, exist_ok=True)
        (runs / "effort-2026-12-27.jsonl").write_text(json.dumps({
            "repo": "org/hub", "n": 42, "title": "Private bug", "difficulty": 2,
            "labels": ["tool-a"], "code_repo": "pub/tool-a",
            "agent_ready": True, "blockers": [], "verdict": "not_started", "files": ["a.py"],
        }) + "\n")
        # Without pub/tool-a in active repos -> skipped
        counts = {}
        cands = state.candidates({}, {"org/hub": {"dir": self.tmp.name, "test": ""}}, counts=counts)
        self.assertEqual(cands, [])
        self.assertEqual(counts.get("repository not listed or not private"), 1)

        # With pub/tool-a in active repos -> included with code_repo preserved
        repos = {
            "org/hub": {"dir": self.tmp.name, "test": ""},
            "pub/tool-a": {"dir": self.tmp.name, "test": "pytest"},
        }
        cands = state.candidates({}, repos)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["code_repo"], "pub/tool-a")

    def test_public_pr_title_never_leaks_private_title(self):
        self.assertEqual(fix._public_pr_title(123, {"summary": "The diff dismisses the push notification dialog."}),
                         "Dismisses the push notification dialog")
        self.assertEqual(fix._public_pr_title(123, {"summary": "local pre-review skipped (GPU busy; judged by PR review_chain)"}),
                         "Fix routed issue #123")
        self.assertEqual(fix._public_pr_title(123, {}), "Fix routed issue #123")

    def test_open_pr_cross_public_uses_safe_branch_no_fixes_and_target_hooks(self):
        origin = Path(self.tmp.name) / "origin"
        clone = Path(self.tmp.name) / "clone"
        origin.mkdir()
        git = lambda cwd, *args: subprocess.run(  # noqa: E731
            ["git", "-c", "user.name=t", "-c", "user.email=t@e.com", "-c", "commit.gpgsign=false",
             "-C", str(cwd), *args], check=True, capture_output=True, text=True)
        git(origin, "init", "-q", "-b", "main")
        (origin / "a.py").write_text("x = 1\n")
        git(origin, "add", "-A")
        git(origin, "commit", "-q", "-m", "init")
        git(self.tmp.name, "clone", "-q", str(origin), str(clone))
        hook = clone / ".git" / "hooks" / "pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n")
        hook.chmod(0o755)

        diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        captured = {}

        def fake_push(repo, tmp_dir, url, branch):
            captured["repo"] = repo
            captured["branch"] = branch
            captured["commit_msg"] = git(tmp_dir, "log", "-1", "--format=%B").stdout
            captured["hooks_path"] = git(tmp_dir, "config", "--get", "core.hooksPath").stdout.strip()

        def fake_pr_create(repo, branch, title, label, body, base=None):
            captured["pr_title"] = title
            captured["pr_body"] = body
            return "https://github.com/pub/tool-a/pull/9"

        real_sh = fix.retry.sh

        def stub_sh(cmd, *a, **kw):
            if cmd[:3] == ["gh", "pr", "list"]:
                return "[]"
            return real_sh(cmd, *a, **kw)

        with mock.patch.dict(os.environ, {
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e.com",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e.com",
             }), \
             mock.patch("writes.allowed", return_value=True), \
             mock.patch("retry.sh", side_effect=stub_sh), \
             mock.patch("writes.push", side_effect=fake_push), \
             mock.patch("writes.label_create"), \
             mock.patch("writes.pr_create", side_effect=fake_pr_create):
            url = fix.open_pr("pub/tool-a", str(clone), 123, "Dismiss notification modal", diff,
                              "Generic body", dry=False, cross_repo=True, is_public=True)

        self.assertEqual(url, "https://github.com/pub/tool-a/pull/9")
        self.assertEqual(captured["branch"], "agent/hub-123")
        self.assertNotIn("Fixes #123", captured["commit_msg"])
        self.assertEqual(captured["pr_title"], "Dismiss notification modal")
        self.assertEqual(captured["hooks_path"], str(clone / ".git" / "hooks"))

    def test_merge_closes_routed_hub_issue(self):
        state.save("org/hub#123", {"status": "pr", "pr": "https://github.com/pub/tool-a/pull/9",
                                   "code_repo": "pub/tool-a"})
        with mock.patch("writes.allowed", return_value=True), \
             mock.patch("loop.review.comment"), \
             mock.patch("writes.pr_merge"), \
             mock.patch("writes.issue_comment") as m_comment, \
             mock.patch("writes.issue_close") as m_close, \
             mock.patch("writes.issue_labels") as m_labels:
            action, refusal = review.merge("pub/tool-a", "https://github.com/pub/tool-a/pull/9", "abc123",
                                           "org/hub#123", dry=False, text="ok", issue_repo="org/hub", n=123)
        self.assertEqual(action, "squash merged")
        self.assertIsNone(refusal)
        m_comment.assert_called_once()
        self.assertEqual(m_comment.call_args[0][:2], ("org/hub", 123))
        m_close.assert_called_once_with("org/hub", 123, True)
        m_labels.assert_called_once_with("org/hub", 123, remove=("agent-wip", "agent-pr", "agent-blocked"))


if __name__ == "__main__":
    unittest.main()
