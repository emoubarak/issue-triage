"""The fix loop against a fake GitHub: a local bare repository, a fake gh and a fake agent. Nothing leaves the machine."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import config
import triage
import writes
from loop import agent, checks, fix, review, run, sandbox, settings, state

FIXED = "def add(a, b):\n    return a + b\n"
BROKEN = "def add(a, b):\n    return a + b + 1\n"
HERE = "import sys\nimport unittest\nsys.path.insert(0, __file__.rsplit('/', 1)[0])\n"
TEST = (HERE + "from calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n"
        "        self.assertEqual(add(2, 2), 4)\n\n\nunittest.main()\n")
WEAK = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_nothing(self):\n        pass\n\n\nunittest.main()\n"


def git(d, *args):
    return subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True, text=True).stdout


class World(unittest.TestCase):
    """A repository "acme/shop" with one bug, and an estimate that says the agent can fix it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="loop-test-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        (self.tmp / "gitconfig").write_text("[user]\n\tname = t\n\temail = t@localhost\n[init]\n\tdefaultBranch = main\n")
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "gh").symlink_to(Path(__file__).with_name("fake_gh.py"))
        env = {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "FAKE_GH": str(self.tmp),
               "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
               "GH_CONFIG_DIR": str(self.tmp / "none"), "AGENT_LOOP_HOME": str(self.tmp / "home")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("GH_TOKEN", "GITHUB_TOKEN", *writes.FLAGS.values()):
            os.environ.pop(name, None)
        seed = self.tmp / "seed"
        seed.mkdir()
        git(seed, "init", "-q")
        (seed / "calc.py").write_text(BROKEN)
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "init")
        self.bare, self.clone = self.tmp / "acme" / "shop.git", self.tmp / "shop"
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(self.bare)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.bare), str(self.clone)], check=True)
        (self.tmp / "home").mkdir()
        self.world(visibility="PRIVATE", issue="OPEN", prs=[], bare=str(self.bare))
        self.agent(FIXED, TEST)

    def world(self, **changes):
        f = self.tmp / "world.json"
        data = json.loads(f.read_text()) if f.exists() else {}
        f.write_text(json.dumps({**data, **changes}))

    def agent(self, code, test, reviewers=None, sandbox_mode="none"):
        script = self.tmp / "agent.py"
        script.write_text(f"from pathlib import Path\nPath('calc.py').write_text({code!r})\n"
                          f"Path('test_add.py').write_text({test!r})\n")
        loop = json.loads(json.dumps(config.DEFAULTS["loop"]))
        loop["fix"].update(type="command", command=[sys.executable, str(script)], sandbox=sandbox_mode)
        loop["review"].update(sandbox="none", **(reviewers or {}))
        common.use_config(self, loop=loop)
        config.load()["output"]["runs_dir"] = str(self.tmp / "runs")
        (self.tmp / "home" / "repos.json").write_text(json.dumps(
            {"acme/shop": {"dir": str(self.clone), "test": ""}}))
        home = mock.patch.object(config, "config_path", lambda: self.tmp / "home" / "config.toml")
        home.start()
        self.addCleanup(home.stop)
        runs = config.runs_dir()
        runs.mkdir(parents=True, exist_ok=True)
        (runs / "effort-2026-01-01.jsonl").write_text(json.dumps(
            {"repo": "acme/shop", "n": 1, "title": "sum", "agent_ready": True, "difficulty": 1, "files": ["calc.py"]}) + "\n")

    def allow(self, *kinds):
        for k in kinds:
            os.environ[writes.FLAGS[k]] = "1"

    def calls(self):
        f = self.tmp / "calls.jsonl"
        return [tuple(json.loads(x)[:2]) for x in f.read_text().splitlines()] if f.exists() else []

    def written(self):
        read = {("repo", "view"), ("issue", "view"), ("issue", "list"), ("pr", "list"), ("pr", "view")}
        return [c for c in self.calls() if c not in read]

    def branches(self):
        return git(self.bare, "branch", "--format=%(refname:short)").split()

    def one_ticket(self, answer=None):
        repos = settings.repositories()
        e = state.candidates(state.load(), repos)[0]
        with mock.patch.object(triage, "ask", lambda *a: (answer or {"blocking": [], "remarks": []}, {}, "m")):
            r = fix.ticket(repos, e)
        state.save("acme/shop#1", r)
        return r


class Repositories(World):
    def test_only_private_repositories(self):
        self.assertEqual(list(settings.repositories()), ["acme/shop"])
        for visibility in ("PUBLIC", None, ""):
            (config.state_dir() / "visibility-cache.json").unlink(missing_ok=True)
            self.world(visibility=visibility)
            self.assertEqual(settings.repositories(), {}, visibility)

    def test_no_write_on_a_public_repository_whatever_the_switches(self):
        self.allow(*writes.FLAGS)
        self.world(visibility="PUBLIC")
        url = "https://github.com/acme/shop/pull/1"
        for call in (lambda: writes.push("acme/shop", str(self.clone), str(self.bare), "agent/1-x"),
                     lambda: writes.pr_create("acme/shop", "agent/1-x", "t", "l", "b"),
                     lambda: writes.pr_merge("acme/shop", url), lambda: writes.pr_close("acme/shop", url, True),
                     lambda: writes.pr_comment("acme/shop", url, "x"),
                     lambda: writes.issue_comment("acme/shop", 1, "x")):
            self.assertRaises(PermissionError, call)
        self.assertEqual(self.written(), [])
        self.assertEqual(self.branches(), ["main"])

    def test_every_write_is_off_by_default_and_only_agent_branches_are_pushed(self):
        url = "https://github.com/acme/shop/pull/1"
        for call in (lambda: writes.push("acme/shop", str(self.clone), str(self.bare), "agent/1-x"),
                     lambda: writes.pr_create("acme/shop", "agent/1-x", "t", "l", "b"),
                     lambda: writes.pr_merge("acme/shop", url), lambda: writes.pr_close("acme/shop", url, True),
                     lambda: writes.label_create("acme/shop", "l", "000000", "d"),
                     lambda: writes.pr_labels("acme/shop", url, add="l")):
            self.assertRaises(PermissionError, call)
        self.allow("push")
        self.assertRaises(PermissionError, writes.push, "acme/shop", str(self.clone), str(self.bare), "main")
        self.assertEqual(self.written(), [])

    def test_never_and_switches(self):
        for name in ("mahdidaemon/agent-loop", "mahdidaemon/issue-triage", "emoubarak/issue-triage"):
            self.assertEqual(settings.excluded(name), "never")
        config.load()["loop"]["never"] = ["acme/shop"]
        (self.tmp / "home" / "choices.json").write_text(json.dumps({"ui": {"loop": {"on": ["acme/shop"]}}}))
        config.load()["loop"]["choices_file"] = "choices.json"
        self.assertEqual(settings.excluded("acme/shop"), "never")


class Ticket(World):
    def test_nothing_is_sent_without_the_switches(self):
        r = self.one_ticket()
        self.assertEqual(r["status"], "ready", r)
        self.assertEqual((self.written(), self.branches()), ([], ["main"]))
        self.assertIn("test_add.py", Path(r["patch"]).read_text())

    def test_pull_request_with_the_switches(self):
        self.allow("push", "pr", "label")
        r = self.one_ticket()
        self.assertEqual(r["status"], "pr", r)
        self.assertEqual(self.branches(), ["agent/1-add-returns-the-wrong-sum", "main"])
        self.assertEqual(self.written(), [("label", "create"), ("pr", "create")])
        self.assertIn("test fails without the fix", r["proof"]["detail"])

    def test_a_test_that_passes_without_the_fix_is_refused_twice_then_rejected(self):
        self.allow("push", "pr", "label")
        self.agent(FIXED, WEAK)
        r = self.one_ticket()
        self.assertEqual((r["status"], r["chances"]), ("rejected", 1), r)
        self.assertEqual((self.written(), self.branches()), ([], ["main"]))

    def test_local_review_blocks(self):
        self.allow("push", "pr", "label")
        r = self.one_ticket({"blocking": ["regression"], "remarks": []})
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(self.written(), [])

    def test_closed_issue(self):
        self.world(issue="CLOSED")
        self.assertEqual(self.one_ticket()["status"], "already_closed")

    def test_the_agent_gets_no_credentials(self):
        os.environ.update(GH_TOKEN="x", AGENT_LOOP_ALLOW_MERGE="1", SSH_AUTH_SOCK="/x")
        env = sandbox.environment()
        for name in ("GH_TOKEN", "SSH_AUTH_SOCK", "AGENT_LOOP_ALLOW_MERGE"):
            self.assertNotIn(name, env)
        self.assertNotEqual(env["GIT_CONFIG_GLOBAL"], str(self.tmp / "gitconfig"))

    @unittest.skipUnless(shutil.which("bwrap") and subprocess.run(
        ["bwrap", "--ro-bind", "/", "/", "true"], capture_output=True).returncode == 0, "bubblewrap not usable here")
    def test_sandbox_writes_only_in_its_copy(self):
        work, outside = self.tmp / "work", self.tmp / "outside"
        work.mkdir()
        wrap = sandbox.wrapper("auto", str(work))
        subprocess.run([*wrap, "sh", "-c", f"echo x > inside; echo x > {outside}"], capture_output=True)
        self.assertTrue((work / "inside").exists())
        self.assertFalse(outside.exists())


class Fixes(World):
    """Cases a review of the port found."""

    @unittest.skipUnless(shutil.which("bwrap") and subprocess.run(
        ["bwrap", "--ro-bind", "/", "/", "true"], capture_output=True).returncode == 0, "bubblewrap not usable here")
    def test_pull_request_through_the_default_sandbox(self):
        self.agent(FIXED, TEST, sandbox_mode="auto")
        # the fake agent script lives in the temporary folder, which the sandbox hides
        config.load()["loop"]["fix"]["writable"] = [str(self.tmp)]
        self.allow("push", "pr", "label")
        r = self.one_ticket()
        self.assertEqual(r["status"], "pr", r)
        code, out = checks.run_shell('echo "$UV_CACHE_DIR" && mkdir -p "$UV_CACHE_DIR"', str(self.clone), 60)
        self.assertEqual(code, 0, out)

    def test_the_gate_stops_a_running_agent(self):
        config.load()["loop"]["fix"]["command"] = [sys.executable, "-c", "import time; time.sleep(60)"]
        with self.assertRaises(agent.Unavailable):
            agent.run(str(self.clone), "true", "p", gate=lambda: "machine wanted back")

    def test_entry_drops_an_estimate_once_the_issue_is_settled(self):
        runs = config.runs_dir()
        folder = runs / "2026-02-02-acme_shop"
        folder.mkdir(parents=True)
        (folder / "1.json").write_text(json.dumps({"n": 1, "title": "sum", "verdict": {"verdict": "done"}}))
        out = subprocess.run([sys.executable, str(common.ROOT / "estimate.py"), "2026-02-02"], capture_output=True,
                             text=True, env={**os.environ, "AGENT_LOOP_CONFIG": str(self.config_file())})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(state.candidates({}, settings.repositories()), [])

    def config_file(self):
        f = self.tmp / "estimate.toml"
        f.write_text(f'[output]\nruns_dir = "{config.runs_dir()}"\n')
        return f

    def test_push_refused_when_origin_is_another_repository(self):
        self.allow("push")
        self.assertRaises(PermissionError, writes.push, "acme/other", str(self.clone), str(self.bare), "agent/1-x")

    def test_documentation_merge_keeps_the_safeguards(self):
        script = self.tmp / "agent.py"
        script.write_text("from pathlib import Path\nPath('CLAUDE.md').write_text('x')\nPath('a.md').write_text('x')\n")
        self.allow("push", "pr", "label", "merge")
        r = self.one_ticket()
        self.assertEqual(r["status"], "pr", r)
        self.assertNotIn(("pr", "merge"), self.written())


class Guards(unittest.TestCase):
    def setUp(self):
        common.use_config(self)

    def diff(self, path, body, header=""):
        return f"diff --git a/{path} b/{path}\n{header}--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}"

    def test_weakened_tests_and_long_diffs(self):
        self.assertIn("weakened", checks.guards(self.diff("tests/test_a.py", "-    assert x\n"), [])[0][0])
        self.assertIn("weakened", checks.guards(self.diff("test_a.py", "", "deleted file mode 100644\n"), [])[0][0])
        self.assertIn("lines of code", checks.guards(self.diff("a.py", "+x\n" * 401), [])[0][0])
        self.assertEqual(checks.guards(self.diff("a.py", "+x\n"), [])[0], [])
        self.assertIn("outside", checks.guards(self.diff("b/x.py", "+x\n"), [], project="a/")[0][0])


class Review(World):
    """A pull request of the loop, then reviewers that are tiny commands printing their verdict."""

    def reviewer(self, **answer):
        full = {"verdict": "merge", "summary": "s", "reasons": [], "changes": "", "real_send": False,
                "send_detail": "", "checks": [], **answer}
        return {"type": "command", "command": [sys.executable, "-c", f"print({json.dumps(json.dumps(full))})"]}

    def opened(self, first, second=None):
        self.agent(FIXED, TEST, reviewers={"first": first, "second": second or {}})
        self.allow("push", "pr", "label")
        self.assertEqual(self.one_ticket()["status"], "pr")

    def passes(self):
        review.review_all(settings.repositories(), say=lambda m: None)

    def test_no_merge_without_the_switch(self):
        self.opened(self.reviewer())
        self.passes()
        self.assertNotIn(("pr", "merge"), self.written())
        self.assertEqual(review.records()["https://github.com/acme/shop/pull/1"]["final"], "merge")

    def test_merge_pins_the_reviewed_commit(self):
        self.opened(self.reviewer())
        self.allow("comment", "merge")
        self.passes()
        self.assertEqual(state.load()["acme/shop#1"]["status"], "merged")
        merges = [json.loads(x) for x in (self.tmp / "calls.jsonl").read_text().splitlines()
                  if json.loads(x)[:2] == ["pr", "merge"]]
        self.assertIn("--match-head-commit", merges[0])

    def test_a_real_send_is_never_merged(self):
        self.opened(self.reviewer(real_send=True), self.reviewer(real_send=True, send_detail="sends a mail"))
        self.allow("comment", "merge", "label", "close")
        self.passes()
        self.assertNotIn(("pr", "merge"), self.written())
        self.assertEqual(state.load()["acme/shop#1"]["status"], "needs_go")

    def test_doubt_without_a_second_reviewer_is_left_to_a_human(self):
        self.opened(self.reviewer(verdict="human"))
        self.allow("comment", "merge", "label", "close")
        self.passes()
        self.assertEqual(state.load()["acme/shop#1"]["status"], "needs_go")
        self.assertFalse({("pr", "merge"), ("pr", "close")} & set(self.written()))

    def test_something_not_found_forbids_the_merge(self):
        missing = [{"item": "api.x", "found": False, "where": "?"}]
        self.opened(self.reviewer(checks=missing), self.reviewer(checks=missing))
        self.allow("comment", "merge")
        self.passes()
        self.assertNotIn(("pr", "merge"), self.written())
        self.assertEqual(state.load()["acme/shop#1"]["status"], "changes")

    def test_something_not_found_but_measured_by_a_test_does_not_forbid_it(self):
        shown = [{"item": "api.x", "found": False, "where": "?", "proved_by": "tests/test_calc.py::T::test_add"}]
        self.opened(self.reviewer(checks=shown))
        self.allow("comment", "merge")
        self.passes()
        self.assertEqual(state.load()["acme/shop#1"]["status"], "merged")

    def test_a_test_that_did_not_fail_without_the_fix_confirms_nothing(self):
        claimed = [{"item": "api.x", "found": False, "where": "?", "proved_by": "test_in_a_browser_that_was_skipped"}]
        self.opened(self.reviewer(checks=claimed), self.reviewer(checks=claimed))
        self.allow("comment", "merge")
        self.passes()
        self.assertNotIn(("pr", "merge"), self.written())
        self.assertEqual(state.load()["acme/shop#1"]["status"], "changes")

    def test_proved_needs_a_measured_proof_and_the_exact_test(self):
        def proved(name, green=True, **proof):
            full = {"ok": True, "measured": True, "failing": ["test_a (m.T.test_a)", "t/x.py::T::test_b", "opens the page"]}
            return review.proved({"proved_by": name}, {"green": green, "proof": {**full, **proof}})
        for name in ("test_a", "t/m.py::T::test_a", "test_a (m.T.test_a)", "test_b", "opens the page"):
            self.assertTrue(proved(name), name)
        for name in ("", "test_", "opens", "test_c"):
            self.assertFalse(proved(name), name)
        self.assertFalse(proved("test_a", green=False))
        self.assertFalse(proved("test_a", measured=False))
        self.assertFalse(review.proved({"proved_by": "test_a"}, None))

    def test_a_hard_ticket_goes_straight_to_the_final_review(self):
        self.opened(self.reviewer(verdict="changes"), self.reviewer())
        f = config.runs_dir() / "effort-2026-01-01.jsonl"
        f.write_text(json.dumps({**json.loads(f.read_text()), "difficulty": 3}) + "\n")
        self.allow("comment", "merge")
        self.passes()
        record = review.records()["https://github.com/acme/shop/pull/1"]
        self.assertNotIn("answer", record)
        self.assertEqual((record["final"], state.load()["acme/shop#1"]["status"]), ("merge", "merged"))

    def test_manual_merge_needs_the_second_reviewer(self):
        self.opened(self.reviewer())
        (self.tmp / "home" / "repos.json").write_text(json.dumps(
            {"acme/shop": {"dir": str(self.clone), "test": "", "manual_merge": True}}))
        self.allow("comment", "merge", "label")
        self.passes()
        self.assertNotIn(("pr", "merge"), self.written())


class Schedule(unittest.TestCase):
    def test_a_cut_counts_for_nothing_and_errors_wait(self):
        common.use_config(self)
        cut = run.error_schedule({"status": "error", "unavailable": "busy"}, None, "2026-01-01", True)
        self.assertEqual((cut["days"], cut["after"]), (0, 0))
        first = run.error_schedule({"status": "error", "transient": True}, None, "2026-01-01", True)
        self.assertEqual(first["days"], 1)
        self.assertGreater(first["after"], 0)


if __name__ == "__main__":
    unittest.main()
