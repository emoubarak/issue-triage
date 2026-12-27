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

    def test_guess_test_detects_vitest_and_replay_keeps_node_modules(self):
        from loop import checks
        repo = Path(self.tmp.name) / "web"
        (repo / "node_modules" / "vitest").mkdir(parents=True)
        (repo / "node_modules" / "vitest" / "vitest.mjs").write_text("")
        (repo / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run --dir src"}}))
        with mock.patch("retry.sh", return_value="package.json\nsrc/app.test.ts\n"):
            cmd = settings.guess_test(str(repo))
        self.assertIn("node_modules/vitest/vitest.mjs run --dir src", cmd)
        self.assertIn(f"{repo}/node_modules", cmd)

        seen = {}

        def fake_shell(command, work, limit):
            seen["cmd"] = command
            return 0, ""

        with mock.patch("loop.checks.clone_at", return_value=("/tmp/clone-1", "")), \
             mock.patch("loop.checks.run_shell", side_effect=fake_shell), \
             mock.patch("loop.checks.shutil.rmtree"):
            checks.replay(str(repo), "HEAD", "", f"{cmd} && cat {repo}/cfg", limit=10)
        self.assertIn(f"{repo}/node_modules", seen["cmd"])
        self.assertIn("/tmp/clone-1/cfg", seen["cmd"])

    def test_reconcile_blocked_clears_replaced_issues(self):
        state.save("o/app#27", {"status": "rejected", "when": "2026-11-24T17:03"})
        state.save("o/app#28", {"status": "rejected", "when": "2026-12-20T10:00",
                                "issue_created_at": "2026-12-19T10:00:00Z"})
        state.save("o/app#29", {"status": "rejected", "when": "2026-12-20T10:00",
                                "issue_created_at": "2026-12-19T10:00:00Z"})
        issues = [
            {"number": 27, "createdAt": "2026-12-24T05:44:38Z", "title": "New issue"},
            {"number": 28, "createdAt": "2026-12-22T08:00:00Z", "title": "Recreated issue"},
            {"number": 29, "createdAt": "2026-12-19T10:00:00Z", "title": "Same issue"},
        ]
        logs = []
        with mock.patch("retry.sh", return_value=json.dumps(issues)):
            retired = loop_run.reconcile_blocked({"o/app": {}}, logs.append, dry=False)
        self.assertEqual(retired, ["o/app#27 (issue replaced)", "o/app#28 (issue replaced)"])
        st = state.load()
        self.assertNotIn("o/app#27", st)
        self.assertNotIn("o/app#28", st)
        self.assertIn("o/app#29", st)

    def test_status_filters_ineligible_blocked_and_sets_tz_on_next_retry(self):
        from datetime import datetime, timedelta
        from loop import status
        self.cfg.write_text(
            '[output]\nruns_dir = "runs"\n'
            '[loop]\nskip_labels = ["content"]\nretry_cooldown_hours = 24\nretry_max_cycles = 3\n'
        )
        config.load.cache_clear()
        when_ok = (datetime.now() - timedelta(hours=2)).isoformat(timespec="minutes")
        state.save("o/app#1", {"status": "rejected", "when": when_ok, "reasons": ["no change"]})
        state.save("o/app#2", {"status": "rejected", "when": when_ok, "reasons": ["wrong"]})
        state.save("o/app#3", {"status": "rejected", "when": when_ok, "auto_retries": 3, "escalated": True, "reasons": ["hard"]})
        ests = {
            ("o/app", 1): {"repo": "o/app", "n": 1, "agent_ready": True, "labels": []},
            ("o/app", 2): {"repo": "o/app", "n": 2, "agent_ready": False, "wrong_repo": True, "labels": ["wrong-repo"]},
            ("o/app", 3): {"repo": "o/app", "n": 3, "agent_ready": False, "labels": []},
        }
        with mock.patch.object(settings, "repositories", return_value={"o/app": {"private": True}}), \
             mock.patch.object(state, "estimates", return_value=ests):
            out = status.collect()
        keys = [b["key"] for b in out["loop"]["blocked"]]
        self.assertEqual(keys, ["o/app#1", "o/app#3"])
        self.assertEqual(out["loop"]["skipped_blocked"], 1)
        nxt = next(b["next_retry"] for b in out["loop"]["blocked"] if b["key"] == "o/app#1")
        self.assertIsNotNone(nxt)
        self.assertIsNotNone(datetime.fromisoformat(nxt).tzinfo)

    def test_reload_argv_replaces_duration(self):
        self.assertEqual(
            loop_run._reload_argv(["--continuous", "--duration", "6h", "--max-open", "10"], 7200),
            ["--continuous", "--duration", "120m", "--max-open", "10"],
        )
        self.assertEqual(
            loop_run._reload_argv(["--continuous", "--duration=6h"], 120),
            ["--continuous", "--duration=5m"],
        )
        self.assertEqual(
            loop_run._reload_argv(["--continuous"], 3600),
            ["--continuous", "--duration", "60m"],
        )


if __name__ == "__main__":
    unittest.main()
