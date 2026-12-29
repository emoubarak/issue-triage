import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from loop import web


class WebUITest(unittest.TestCase):
    def setUp(self):
        self._old_demo = web.DEMO
        web.DEMO = True
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        web.DEMO = self._old_demo

    def test_index_and_status_demo(self):
        html = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/").read().decode("utf-8")
        self.assertIn("Agent Loop", html)
        self.assertIn(">Models</button>", html)
        data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/status").read().decode("utf-8"))
        self.assertTrue(data["demo"])
        self.assertGreaterEqual(len(data["prs"]), 1)
        self.assertIn("demo/web-shop", data["repos"])
        self.assertTrue(data["repos"]["demo/web-shop"]["tools"]["ui_check"])
        self.assertEqual(data["loop"]["week"]["merged"], 4)
        self.assertEqual(data["loop"]["merged_total"], 18)
        self.assertGreaterEqual(len(data["loop"]["recent_merged"]), 1)
        self.assertIn("Merged 7d", html)
        self.assertIn("in 7 days", html)
        self.assertIn("Recently merged", html)

    def test_index_neutral_controls_and_accessibility(self):
        html = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/").read().decode("utf-8")
        self.assertNotIn("<select", html.lower())
        self.assertNotIn("—", html)
        self.assertIn('"listbox"', html)
        self.assertIn('aria-haspopup="listbox"', html)
        self.assertIn("ArrowDown", html)
        self.assertIn("Escape", html)
        self.assertIn("prefers-reduced-motion", html)
        self.assertIn(":focus-visible", html)
        self.assertIn("@media (pointer:coarse)", html)
        self.assertIn("in-hub", html)

    def test_serves_geist_fonts(self):
        for path in ("/fonts/Geist.woff2", "/fonts/GeistMono.woff2"):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "font/woff2")
                self.assertGreater(len(resp.read()), 1000)

    def test_fetch_open_prs_uses_owner_flags(self):
        from unittest import mock

        seen = {}

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["gh", "api"]:
                return mock.Mock(returncode=0, stdout="renamed-owner\n")
            if cmd[:3] == ["gh", "pr", "view"]:
                return mock.Mock(returncode=0, stdout=json.dumps({"statusCheckRollup": [
                    {"__typename": "CheckRun", "name": "check", "status": "COMPLETED", "conclusion": "FAILURE"}]}))
            seen["cmd"] = cmd
            out = json.dumps([{"repository": {"nameWithOwner": "org/repo"}, "number": 7,
                               "title": "Fix bug", "url": "https://github.com/org/repo/pull/7",
                               "createdAt": "2026-12-27T12:00:00Z"}])
            return mock.Mock(returncode=0, stdout=out)

        with mock.patch("loop.web.config.load", return_value={"github": {"owners": ["org", "org2"]}}), \
             mock.patch("loop.web.settings.loop", return_value={"label": "agent-local"}), \
             mock.patch("loop.web.subprocess.run", side_effect=fake_run):
            prs = web._fetch_open_prs({"https://github.com/org/repo/pull/7": {"measured_green": True}})
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0]["repo"], "org/repo")
        self.assertEqual(prs[0]["ci"], "failed")
        self.assertIn("--owner", seen["cmd"])
        self.assertIn("org2", seen["cmd"])
        self.assertIn("renamed-owner", seen["cmd"])
        self.assertNotIn("--", seen["cmd"])

    def test_ci_state_reads_github_rollup(self):
        self.assertEqual(web.ci_state([]), "none")
        self.assertEqual(web.ci_state(None), "unknown")
        ok = [{"status": "COMPLETED", "conclusion": "SUCCESS"},
              {"status": "COMPLETED", "conclusion": "SKIPPED"}]
        self.assertEqual(web.ci_state(ok), "ok")
        self.assertEqual(web.ci_state(ok + [{"status": "IN_PROGRESS"}]), "running")
        self.assertEqual(web.ci_state(ok + [{"status": "COMPLETED", "conclusion": "FAILURE"}]), "failed")
        self.assertEqual(web.ci_state([{"state": "PENDING"}]), "running")
        self.assertEqual(web.ci_state([{"state": "SUCCESS"}, {"state": "ERROR"}]), "failed")

    def test_post_endpoints_demo(self):
        for ep, payload in (("/api/repo", {"repo": "demo/web-shop", "mode": "pr-only"}),
                            ("/api/chains", {"fix_chain": "local:local-model"}),
                            ("/api/retry", {"key": "demo/mobile-app#29"})):
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}{ep}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            res = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
            self.assertTrue(res["ok"])

    def test_post_retry_resets_ticket_live(self):
        from unittest import mock

        web.DEMO = False
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/retry",
            data=json.dumps({"key": "o/app#29"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with mock.patch("loop.web.retry_ticket.reset_tickets", return_value=["o/app#29"]) as m_reset:
            res = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["reset"], ["o/app#29"])
        m_reset.assert_called_once_with(["o/app#29"])

    def test_mutate_choices_bumps_shared_rev(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            choices = Path(tmp) / "data.json"
            choices.write_text(json.dumps({"rev": 41, "ui": {"theme": "dark"}, "notes": {"a": "b"}}), encoding="utf-8")
            with mock.patch("loop.web._choices_path", return_value=choices):
                web._mutate_choices(lambda lp: lp.update({"on": ["org/repo"]}))
            saved = json.loads(choices.read_text(encoding="utf-8"))
            self.assertEqual(saved["rev"], 42)
            self.assertEqual(saved["ui"]["theme"], "dark")
            self.assertEqual(saved["ui"]["loop"]["on"], ["org/repo"])
            self.assertEqual(saved["notes"], {"a": "b"})

    def test_continuous_refreshes_repositories_live(self):
        import argparse
        import tempfile
        from pathlib import Path
        from unittest import mock
        from loop import run as loop_run

        repos = {"org/old": {"dir": "/tmp/old", "test": "", "private": True}}
        calls = []

        def fake_refresh():
            calls.append(1)
            return {"org/old": {"dir": "/tmp/old", "test": "", "private": True},
                    "org/public-opted": {"dir": "/tmp/pub", "test": "", "private": False}}

        seen_repos = {}

        def fake_candidates(_everything, current_repos):
            seen_repos.update(current_repos)
            return []

        opts = argparse.Namespace(duration=1, max_open=5, entry_every=60, gap=1, dry=True, no_entry=True, no_review=True)
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch("loop.run.config.runs_dir", return_value=Path(tmp)), \
             mock.patch("loop.run.paused", side_effect=["", "done", "done"]), \
             mock.patch("loop.run._git_head", return_value=""), \
             mock.patch("loop.run.close_done", return_value=[]), \
             mock.patch("loop.run.reconcile_blocked", return_value=[]), \
             mock.patch("loop.run.ci_watch.check_all", return_value=None), \
             mock.patch("loop.run.open_count", return_value=0), \
             mock.patch("loop.run.state.load", return_value={}), \
             mock.patch("loop.run.state.candidates", side_effect=fake_candidates), \
             mock.patch("loop.run.write_summary"):
            code = loop_run.continuous(repos, opts, refresh_repos=fake_refresh)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("org/public-opted", seen_repos)


if __name__ == "__main__":
    unittest.main()
