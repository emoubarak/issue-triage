"""Incremental triage and estimate: skip unchanged issues, re-triage on HEAD or issue change, --full overrides."""
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import demo  # noqa: E402
import triage  # noqa: E402


class IncrementalUnitTest(unittest.TestCase):
    def test_is_unchanged_with_head_and_updated_at(self):
        prev = {"verdict": {"verdict": "not_started"}, "head": "abc123", "updated_at": "2026-12-20T10:00:00Z"}
        self.assertTrue(triage.is_unchanged(prev, 1000, True, "abc123", 900, "2026-12-20T10:00:00Z"))
        # Missing effort for an open actionable verdict -> must not skip
        self.assertFalse(triage.is_unchanged(prev, 1000, False, "abc123", 900, "2026-12-20T10:00:00Z"))
        # Done verdict does not require an effort file
        done = {"verdict": {"verdict": "done"}, "head": "abc123", "updated_at": "2026-12-20T10:00:00Z"}
        self.assertTrue(triage.is_unchanged(done, 1000, False, "abc123", 900, "2026-12-20T10:00:00Z"))
        # HEAD moved -> re-triage
        self.assertFalse(triage.is_unchanged(prev, 1000, True, "def456", 900, "2026-12-20T10:00:00Z"))
        # Issue updated -> re-triage
        self.assertFalse(triage.is_unchanged(prev, 1000, True, "abc123", 900, "2026-12-21T10:00:00Z"))

    def test_is_unchanged_legacy_fallback_by_timestamps(self):
        prev = {"verdict": {"verdict": "partial"}}
        t_mtime = datetime(2026, 12, 27, 21, 30, tzinfo=timezone.utc).timestamp()
        old_commit = int(datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc).timestamp())
        new_commit = int(datetime(2026, 12, 27, 21, 40, tzinfo=timezone.utc).timestamp())
        self.assertTrue(triage.is_unchanged(prev, t_mtime, True, "abc", old_commit, "2026-12-25T10:00:00Z"))
        self.assertFalse(triage.is_unchanged(prev, t_mtime, True, "abc", new_commit, "2026-12-25T10:00:00Z"))
        self.assertFalse(triage.is_unchanged(prev, t_mtime, True, "abc", old_commit, "2026-12-27T21:35:00Z"))
        # Missing updatedAt never silently skips
        self.assertFalse(triage.is_unchanged(prev, t_mtime, True, "abc", old_commit, ""))

    def test_latest_triage_records_falls_back_to_effort_jsonl(self):
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder)
            day_dir = runs / "2026-12-20-acme_shop"
            day_dir.mkdir()
            (day_dir / "7.json").write_text(json.dumps({
                "n": 7, "verdict": {"verdict": "partial"}, "head": "abc", "updated_at": "2026-12-19T00:00:00Z",
            }))
            mtime = (day_dir / "7.json").stat().st_mtime
            # Without effort file or jsonl entry -> has_effort is False
            rec = triage.latest_triage_records(runs, "acme/shop")
            self.assertFalse(rec[7][2])
            # With matching effort-*.jsonl entry -> has_effort is True
            (runs / "effort-2026-12-20.jsonl").write_text(json.dumps({
                "repo": "acme/shop", "n": 7, "agent_ready": False, "estimated_at": mtime + 5,
            }) + "\n")
            rec2 = triage.latest_triage_records(runs, "acme/shop")
            self.assertTrue(rec2[7][2])
            # Same-day triage folder skips re-triage so estimate.py --repo <day> can finish it
            rec_same_day = triage.latest_triage_records(runs, "acme/shop", day="2026-12-20")
            self.assertTrue(rec_same_day[7][2])


class BusyLockCloudFallbackTest(unittest.TestCase):
    def test_continuous_falls_back_to_cloud_while_busy_lock_held(self):
        import fcntl
        import os
        from unittest import mock
        import config
        from loop import run as loop_run

        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            cfg = tmp / "config.toml"
            cfg.write_text(
                '[output]\nruns_dir = "runs"\n'
                '[loop]\nbusy_lock = "weekly.lock"\n'
                'fix_chain = "local:local-model, opencode-go/deepseek-v4.1-flash"\n'
                'frontier_daily_limit = 0\n'
            )
            runs = tmp / "runs"
            runs.mkdir()
            (runs / "effort-2026-12-27.jsonl").write_text(json.dumps({
                "repo": "acme/shop", "n": 1, "title": "Fix bug", "difficulty": 2,
                "agent_ready": True, "blockers": [], "verdict": "not_started", "files": ["a.py"],
            }) + "\n")
            seen = []

            def fake_handle(repos, e, o, report, continuous, skip_local=False):
                seen.append((f"{e['repo']}#{e['n']}", skip_local))
                return {"status": "pr", "pr": "https://github.com/acme/shop/pull/1"}, None

            with mock.patch.dict(os.environ, {"ISSUE_TRIAGE_CONFIG": str(cfg), "ISSUE_TRIAGE_HOME": str(tmp)}):
                config.load.cache_clear()
                try:
                    with open(tmp / "weekly.lock", "a") as held:
                        fcntl.flock(held, fcntl.LOCK_EX)
                        self.assertTrue(loop_run.busy())
                        opts = mock.Mock(duration=30, max_open=10, entry_every=60, gap=0, dry=True,
                                         no_entry=False, no_review=True)
                        with mock.patch.object(loop_run, "paused", return_value=""), \
                             mock.patch.object(loop_run, "not_ready", return_value=""), \
                             mock.patch.object(loop_run, "open_count", return_value=0), \
                             mock.patch.object(loop_run, "close_done", return_value=[]), \
                             mock.patch.object(loop_run, "reconcile_blocked", return_value=[]), \
                             mock.patch.object(loop_run.ci_watch, "check_all", return_value=[]), \
                             mock.patch.object(loop_run, "handle", side_effect=fake_handle), \
                             mock.patch.object(loop_run, "follow_up", return_value=False):
                            code = loop_run.continuous({"acme/shop": {"dir": str(tmp), "test": "true"}}, opts)
                    self.assertEqual(code, 0)
                    self.assertEqual(seen, [("acme/shop#1", True)])
                finally:
                    config.load.cache_clear()

    def test_mid_run_local_cut_falls_back_to_cloud_with_cloud_gate_only(self):
        import os
        from unittest import mock
        import config
        from loop import agent

        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            cfg = tmp / "config.toml"
            cfg.write_text(
                '[output]\nruns_dir = "runs"\n'
                '[loop]\nfix_chain = "local:local-model, opencode-go/deepseek-v4.1-flash"\n'
                'frontier_daily_limit = 0\n'
                '[loop.fix]\ntype = "runner"\ncommand = ["true"]\n'
            )
            calls = []

            def fake_runner(fix, d, test, prompt, start, out, gate, base_ref="origin/HEAD"):
                calls.append(("local", gate() if gate else ""))
                raise agent.Unavailable("another client is using the local model")

            def fake_cloud(fix, entry, d, test, prompt, start, out, gate, base_ref="origin/HEAD"):
                calls.append(("cloud", gate() if gate else ""))
                (out / "report.json").write_text(json.dumps({"model": entry["raw"], "status": "done"}))
                (out / "diff.patch").write_text("")

            with mock.patch.dict(os.environ, {"ISSUE_TRIAGE_CONFIG": str(cfg), "ISSUE_TRIAGE_HOME": str(tmp)}):
                config.load.cache_clear()
                try:
                    with mock.patch.object(agent, "_runner", side_effect=fake_runner), \
                         mock.patch.object(agent, "_command_entry", side_effect=fake_cloud):
                        _, model = agent.run(
                            str(tmp), "true", "p",
                            gate=lambda: "another client is using the local model",
                            cloud_gate=lambda: "",
                            repo="acme/shop", difficulty=1, dry=True,
                        )
                    self.assertEqual(model, "opencode-go/deepseek-v4.1-flash")
                    self.assertEqual(calls, [("local", "another client is using the local model"), ("cloud", "")])
                finally:
                    config.load.cache_clear()


class IncrementalPipelineTest(unittest.TestCase):
    def test_second_run_skips_unchanged_and_reacts_to_commit_or_full(self):
        demo.Model.seen.clear()
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            env, server = demo.setup(tmp)
            try:
                # 1. First pass triages all 3 issues and estimates #2
                r1 = subprocess.run(["bash", str(ROOT / "run.sh")], env=env, check=True,
                                    capture_output=True, text=True, timeout=120)
                calls_after_first = len(demo.Model.seen)
                self.assertGreater(calls_after_first, 0)
                today_dir = tmp / "runs" / f"{date.today()}-acme_shop"
                one = json.loads((today_dir / "1.json").read_text())
                self.assertTrue(one.get("head"))
                self.assertEqual(one.get("updated_at"), "2020-01-01T00:00:00Z")

                # 2. Second pass with nothing changed: 0 LLM calls, skips all 3, keeps effort file intact
                r2 = subprocess.run(["bash", str(ROOT / "run.sh")], env=env, check=True,
                                    capture_output=True, text=True, timeout=120)
                self.assertEqual(len(demo.Model.seen), calls_after_first)
                self.assertIn("skip acme/shop: 3 unchanged open issue(s)", r2.stdout)
                effort = (tmp / "runs" / f"effort-{date.today()}.jsonl").read_text().splitlines()
                self.assertEqual([json.loads(line)["n"] for line in effort], [2])

                # 3. Only issue #2 updatedAt changes -> only #2 is re-triaged
                gh_path = tmp / "bin" / "gh"
                gh_src = gh_path.read_text()
                gh_path.write_text(gh_src.replace(
                    '[{"number": int(n), "updatedAt": "2020-01-01T00:00:00Z"} for n in ISSUES]',
                    '[{"number": int(n), "updatedAt": "2026-06-01T00:00:00Z" if int(n) == 2 else "2020-01-01T00:00:00Z"} for n in ISSUES]',
                ))
                before_issue_update = len(demo.Model.seen)
                r3 = subprocess.run(["bash", str(ROOT / "run.sh")], env=env, check=True,
                                    capture_output=True, text=True, timeout=120)
                self.assertIn("incremental acme/shop: skipping 2 unchanged, triaging 1", r3.stdout)
                # 1 triage call + 1 estimate call for issue #2 (since 2.json became newer than 2.effort.json)
                self.assertEqual(len(demo.Model.seen) - before_issue_update, 2)

                # 4. New commit on origin/main -> all 3 issues are re-triaged
                origin = tmp / "origin"
                (origin / "shop.py").write_text((origin / "shop.py").read_text() + "\n# touch\n")
                demo.git(origin, "commit", "-q", "-am", "Minor change")
                before_commit = len(demo.Model.seen)
                r4 = subprocess.run(["bash", str(ROOT / "run.sh")], env=env, check=True,
                                    capture_output=True, text=True, timeout=120)
                self.assertNotIn("skip acme/shop", r4.stdout)
                self.assertGreater(len(demo.Model.seen) - before_commit, 2)

                # 5. --full forces re-triage even when nothing changed
                before_full = len(demo.Model.seen)
                r5 = subprocess.run(["bash", str(ROOT / "run.sh"), "--full"], env=env, check=True,
                                    capture_output=True, text=True, timeout=120)
                self.assertNotIn("skip acme/shop", r5.stdout)
                self.assertGreater(len(demo.Model.seen) - before_full, 2)
                self.assertIn("CLOSABLE", r1.stdout)
                self.assertIn("CLOSABLE", r5.stdout)
            finally:
                server.shutdown()
                server.server_close()

    def test_explicit_issue_numbers_never_skipped(self):
        demo.Model.seen.clear()
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            env, server = demo.setup(tmp)
            try:
                subprocess.run(["bash", str(ROOT / "run.sh")], env=env, check=True,
                               capture_output=True, text=True, timeout=120)
                before = len(demo.Model.seen)
                subprocess.run(
                    [sys.executable, str(ROOT / "triage.py"), "--incremental",
                     "--repo", "acme/shop", "--dir", str(tmp / "src" / "acme" / "shop"), "2"],
                    env=env, check=True, capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(len(demo.Model.seen) - before, 1)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
