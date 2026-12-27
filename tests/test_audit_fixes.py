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
import estimate  # noqa: E402
from loop import run as loop_run  # noqa: E402
from loop import settings, state  # noqa: E402


class AuditFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "config.toml"
        self.cfg.write_text(
            '[output]\nruns_dir = "runs"\n'
            '[loop]\nskip_labels = ["content", "local-inference"]\nstatus_labels = true\n'
        )
        self.env = mock.patch.dict(os.environ, {
            "ISSUE_TRIAGE_CONFIG": str(self.cfg),
            "ISSUE_TRIAGE_HOME": self.tmp.name,
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        config.load.cache_clear()
        self.addCleanup(config.load.cache_clear)

    def test_issue_labels_parses_inline_dossier_header(self):
        dossier = (
            "# Issue #101: foo\n"
            "Created 2026-12-05, updated 2026-12-27, labels: enhancement, P3, content, wrong-repo\n\nbody\n"
        )
        self.assertEqual(estimate.issue_labels(dossier), ["enhancement", "P3", "content", "wrong-repo"])
        self.assertEqual(estimate.skip_label(dossier), "content")
        self.assertEqual(estimate.issue_labels("# Issue #1\nCreated 2026-12-01, labels: none\n"), [])
        self.assertEqual(estimate.issue_labels("labels: bug, ready\n"), ["bug", "ready"])

    def test_state_skips_skip_labels_and_reads_effort_mtime(self):
        self.assertTrue(state.skip_labeled({"labels": ["enhancement", "content"]}))
        self.assertFalse(state.skip_labeled({"labels": ["bug", "ready"]}))
        self.assertFalse(state.is_eligible_estimate({"agent_ready": True, "labels": ["Content"]}, "o/app"))

        run_dir = config.runs_dir() / "2026-12-27-o_app"
        run_dir.mkdir(parents=True)
        triage_f = run_dir / "42.json"
        effort_f = run_dir / "42.effort.json"
        triage_f.write_text("{}")
        effort_f.write_text("{}")
        os.utime(triage_f, (1000, 1000))
        os.utime(effort_f, (2000, 2000))
        self.assertEqual(state.last_triages()[("o/app", 42)], 2000)

    def test_reconcile_blocked_updates_merged_and_closed_prs(self):
        state.save("o/app#12", {"status": "needs_go", "pr": "https://github.com/o/app/pull/15"})
        state.save("o/app#13", {"status": "pr", "pr": "https://github.com/o/app/pull/16"})
        state.save("o/app#14", {"status": "needs_go", "pr": "https://github.com/o/app/pull/17"})

        def fake_sh(cmd, **kw):
            joined = " ".join(cmd)
            if "pull/15" in joined:
                return json.dumps({"state": "MERGED"})
            if "pull/16" in joined:
                return json.dumps({"state": "CLOSED"})
            if "pull/17" in joined:
                return json.dumps({"state": "OPEN"})
            return "[]"

        logs = []
        with mock.patch("retry.sh", side_effect=fake_sh), \
             mock.patch("writes.issue_labels") as m_labels:
            retired = loop_run.reconcile_blocked({"o/app": {}}, logs.append, dry=False)
        self.assertEqual(retired, ["o/app#12 (pr merged)", "o/app#13 (pr closed)"])
        st = state.load()
        self.assertEqual(st["o/app#12"]["status"], "merged")
        self.assertEqual(st["o/app#13"]["status"], "pr_closed")
        self.assertEqual(st["o/app#14"]["status"], "needs_go")
        m_labels.assert_called_once_with("o/app", 12, remove=("agent-wip", "agent-blocked"))

    def test_repositories_skips_archived(self):
        repos_file = Path(self.tmp.name) / "repos.json"
        repos_file.write_text(json.dumps({
            "o/live": {"dir": "/tmp"},
            "o/old": {"dir": "/tmp"},
        }))
        with mock.patch.object(settings, "_repo_meta", side_effect=lambda r: (True, r == "o/old")):
            res = settings.repositories()
        self.assertEqual(list(res.keys()), ["o/live"])

    def test_base_ref_respects_configured_base_branch(self):
        import triage
        from loop import fix
        self.cfg.write_text(
            '[output]\nruns_dir = "runs"\n'
            '[loop]\nchoices_file = "choices.json"\n'
        )
        (Path(self.tmp.name) / "choices.json").write_text(json.dumps({
            "ui": {"loop": {"repos": {"org/app": {"base_branch": "develop"}}}}
        }))
        config.load.cache_clear()
        self.assertEqual(triage._base_ref("org/app"), "origin/develop")
        self.assertEqual(estimate._base_ref("org/app"), "origin/develop")
        self.assertEqual(triage._base_ref("o/other"), "origin/HEAD")
        with mock.patch("loop.fix.agent.report", return_value=({"base": "abc"}, "diff --git a/x b/x\n--- a/x\n+++ b/x\n")), \
             mock.patch("loop.fix.checks.blocks", return_value=[("x", "")]), \
             mock.patch("loop.fix.retry.sh", return_value=""), \
             mock.patch("loop.fix.subprocess.run", return_value=mock.Mock(returncode=0, stdout="")) as m_run:
            self.assertTrue(fix.base_unchanged("/tmp/repo", "id1", base_ref="origin/develop"))
        self.assertIn("origin/develop", m_run.call_args[0][0])

    def test_safeguards_hold_pr_targeting_wrong_base_branch(self):
        from loop import review
        self.cfg.write_text(
            '[output]\nruns_dir = "runs"\n'
            '[loop]\nchoices_file = "choices.json"\n'
        )
        (Path(self.tmp.name) / "choices.json").write_text(json.dumps({
            "ui": {"loop": {"repos": {"org/web": {"mode": "auto-merge", "base_branch": "develop"}}}}
        }))
        config.load.cache_clear()
        measured = {"green": True, "proof": {"ok": True, "measured": True}}
        hold_main = review.safeguards("org/web", {"manual_merge": True},
                                      {"baseRefName": "main", "labels": [], "commits": []}, "", measured, {})
        self.assertTrue(any("not configured base_branch develop" in x for x in hold_main["hold"]))
        ok_dev = review.safeguards("org/web", {"manual_merge": True},
                                   {"baseRefName": "develop", "labels": [], "commits": []}, "", measured, {})
        self.assertEqual(ok_dev["hold"], [])


if __name__ == "__main__":
    unittest.main()
