"""Checks of a diff and of the choice of tickets, ported from the French fork."""
import json
import subprocess
import unittest

import common
import config
from loop import checks, fix, run, settings, state


def diff(path, body, header=""):
    return f"diff --git a/{path} b/{path}\n{header}--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}"


NEW = "new file mode 100644\n"


class Command(unittest.TestCase):
    cfg = {"test": "cd one && run", "tests": {"one/": "cd one && run", "two/": "cd two && run"}}

    def test_folder_of_the_ticket(self):
        self.assertEqual(checks.test_command(self.cfg, ["two/a.py"]), ("cd two && run", "two/"))

    def test_default_without_files_and_simple_repository(self):
        self.assertEqual(checks.test_command(self.cfg, []), ("cd one && run", "one/"))
        self.assertEqual(checks.test_command({"test": "make test"}, ["a.py"]), ("make test", None))

    def test_a_project_without_a_command_runs_its_own_tests(self):
        command, scope = checks.test_command(self.cfg, ["three/a.py"])
        self.assertEqual(scope, "three/")
        self.assertIn("p='three/'", command)

    def test_no_command_at_all_runs_every_python_and_javascript_test(self):
        command, _ = checks.test_command({}, ["a.py"])
        self.assertIn("test_*.py", command)
        self.assertIn("*.test.mjs", command)


class Guards(unittest.TestCase):
    def setUp(self):
        common.use_config(self)

    def test_new_test_outside_the_scope(self):
        self.assertTrue(checks.guards(diff("b/test_x.py", "+x\n", NEW), [], scope="a/")[0])
        self.assertFalse(checks.guards(diff("a/test_x.py", "+x\n", NEW), [], scope="a/")[0])

    def test_named_like_a_test_outside_a_test_folder(self):
        self.assertFalse(checks.guards(diff("lib/sources.test.py", "+x\n", NEW), [])[0])
        self.assertIn("weakened", checks.guards(diff("lib/sources.test.py", "-assert 1\n"), [])[0][0])

    def test_adding_to_a_test_and_removing_comments_is_fine(self):
        self.assertFalse(checks.guards(diff("tests/test_a.py", "+more\n-# old note\n-\n"), [])[0])

    def test_other_files_go_to_the_reviewer_not_to_a_refusal(self):
        d = diff("a.py", "+x\n") + diff("version.py", "+2\n") + diff("docs/index.html", "+y\n")
        self.assertEqual(checks.guards(d, ["a.py"])[0], [])
        self.assertIn("version.py", checks.beyond(["a.py", "version.py"], ["a.py"]))
        self.assertEqual(checks.beyond(["docs/a.md", "tests/test_a.py"], ["a.py"]), [])

    def test_another_project_of_a_monorepo(self):
        self.assertTrue(checks.guards(diff("other/a.py", "+x\n"), ["mine/a.py"], project="mine/")[0])

    def test_tests_docs_and_data_are_not_counted(self):
        d = "".join(diff(p, "+x\n" * 500) for p in ("tests/test_a.py", "docs/a.md", "data/a.json"))
        self.assertEqual(checks.code_lines(d), 0)

    def test_order_for_reviewers(self):
        d = diff("a.md", "+x\n") + diff("test_a.py", "+x\n") + diff("a.py", "+x\n")
        self.assertEqual([p for p, _ in checks.blocks(checks.ordered(d))], ["a.py", "test_a.py", "a.md"])


class RedBase(unittest.TestCase):
    """Comparison of two outputs step by step; replay is stubbed."""

    def compare(self, with_fix, base):
        results = iter([with_fix, base])
        real, checks.replay = checks.replay, lambda *a, **k: next(results)
        self.addCleanup(setattr, checks, "replay", real)
        return checks.compare_base("d", "0" * 40, "diff", "a && b")

    def out(self, *steps):
        return "".join(f"{checks.STEP} {i}\n{text}" + (f"{checks.STEP} {i} red\n" if text else "")
                       for i, text in enumerate(steps))

    def test_same_failures_as_the_base_are_accepted(self):
        red = self.out("FAIL: test_old (m.T)\n", "")
        self.assertTrue(self.compare((1, red), (1, red))["ok"])

    def test_a_broken_step_after_and_is_refused(self):
        r = self.compare((1, self.out("FAIL: test_old (m.T)\n", "boom\n")), (1, self.out("FAIL: test_old (m.T)\n", "")))
        self.assertFalse(r["ok"])

    def test_new_failure_unnamed_step_and_timeout_are_refused(self):
        base = (1, self.out("FAIL: test_old (m.T)\n", ""))
        self.assertFalse(self.compare((1, self.out("FAIL: test_old (m.T)\nFAIL: test_new (m.T)\n", "")), base)["ok"])
        self.assertFalse(self.compare((1, self.out("crash\n", "")), base)["ok"])
        self.assertFalse(self.compare(("timeout", ""), base)["ok"])

    def test_a_suite_missing_an_npm_package_is_not_a_red_base(self):
        red = self.out("Error: Cannot find module 'jsdom'\n\u2716 tests/ui.test.js (22.1ms)\n", "")
        r = self.compare((1, red), (1, red))
        self.assertEqual((r["ok"], r.get("not_runnable")), (False, True))
        self.assertIn("jsdom", r["detail"])
        own = self.out("Error: Cannot find module './new.js'\n\u2716 tests/ui.test.js (22.1ms)\n", "")
        self.assertTrue(self.compare((1, own), (1, own))["ok"])      # a file of the repository: an ordinary failure

    def test_output_without_any_name_is_refused(self):
        self.assertFalse(self.compare((1, "boom"), (1, "boom"))["ok"])

    def test_node_names_and_sequence(self):
        self.assertEqual(checks.failures("\u2716 adds (1.5ms)\nnot ok 2 - subtracts\n"), {"adds", "subtracts"})
        s = checks.sequence("pytest -x tests && node --test")
        self.assertNotIn(" -x", s)
        self.assertEqual(s.count(checks.STEP), 4)


class NodePackages(unittest.TestCase):
    """The clone of a replay finds the npm packages installed in the owner's copy, and its diff stays clean."""

    def test_replay_links_the_installed_packages(self):
        tmp = common.use_config(self, loop={"fix": {**config.DEFAULTS["loop"]["fix"], "sandbox": "none"}})
        d = tmp / "app"
        for folder in (d, d / "web"):
            (folder / "node_modules" / "dep").mkdir(parents=True)
            (folder / "package.json").write_text("{}")
        (d / "plain").mkdir()
        (d / "plain" / "a.txt").write_text("x")
        (d / ".gitignore").write_text("node_modules/\n")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "one"]):
            subprocess.run(["git", "-C", str(d), *args], check=True)
        code, out = checks.replay(str(d), "HEAD", "", "ls -d node_modules/dep web/node_modules/dep; git status --short; "
                                  "git ls-files --others --exclude-standard")
        self.assertEqual((code, out.split()), (0, ["node_modules/dep", "web/node_modules/dep"]))


class Selection(unittest.TestCase):
    def setUp(self):
        self.tmp = common.use_config(self)

    def estimate(self, *lines):
        config.runs_dir().mkdir(parents=True, exist_ok=True)
        (config.runs_dir() / f"effort-{len(list(config.runs_dir().glob('effort-*')))}.jsonl").write_text(
            "".join(json.dumps(x) + "\n" for x in lines) + '{"half written')

    def test_large_documentation_tickets_are_left_out_and_named(self):
        e = {"repo": "a/b", "n": 1, "agent_ready": True, "estimated_lines": 500, "files": ["README.md"]}
        self.estimate(e, {**e, "n": 2, "estimated_lines": None}, {**e, "n": 3, "files": ["a.py", "a.md"]})
        counts, names = {}, {}
        left = state.candidates({}, {"a/b": {}}, counts, names)
        self.assertEqual([x["n"] for x in left], [2, 3])
        self.assertEqual(names["documentation or labels estimated too long"], ["a/b#1"])

    def test_latest_estimate_wins_and_a_line_being_written_is_read_around(self):
        self.estimate({"repo": "a/b", "n": 1, "agent_ready": True})
        self.estimate({"repo": "a/b", "n": 1, "agent_ready": False})
        self.assertEqual(state.candidates({}, {"a/b": {}}), [])

    def test_to_try(self):
        self.assertTrue(state.to_try({"status": "abandoned"}))
        self.assertFalse(state.to_try({"status": "abandoned", "abandon_final": True}))
        self.assertTrue(state.to_try({"status": "changes"}))
        self.assertFalse(state.to_try({"status": "changes", "chances": 1}))
        self.assertFalse(state.to_try({"status": "error", "days": 3}))
        self.assertTrue(state.to_try({"status": "rejected", "version": 0}))

    def test_state_written_in_one_piece(self):
        state.save("a/b#1", {"status": "pr"})
        state.save("a/b#2", {"status": "rejected"})
        self.assertEqual(sorted(state.load()), ["a/b#1", "a/b#2"])
        self.assertEqual(list(config.runs_dir().glob("*.tmp")), [])
        state.save("a/b#3", {}, dry=True)
        self.assertNotIn("a/b#3", state.load())


class Words(unittest.TestCase):
    def setUp(self):
        common.use_config(self)

    def test_verdict_forms(self):
        self.assertEqual(fix.verdict({"blocking": [], "remarks": ["r"]}), ([], ["r"]))
        self.assertEqual(fix.verdict(["bad"]), (["bad"], []))
        self.assertTrue(fix.verdict({"accept": True})[0])

    def test_durations_cuts_and_errors(self):
        self.assertEqual((run.duration("7h30"), run.duration("90m")), (27000, 5400))
        self.assertRaises(Exception, run.duration, "soon")
        record = {}
        for _ in range(run.CUTS_MAX + 1):
            record = run.error_schedule({"status": "error", "unavailable": "x", "transient": True}, record or None,
                                        "2026-01-01", True)
            record["when"] = "2026-01-01T00:00"
        self.assertEqual(record["days"], 1)          # cut too often the same day: counted
        line = run.summary_line("a/b#1", "t", {"status": "error", "unavailable": "game", "days": 0})
        self.assertIn("cut", line)

    def test_deploying_workflow(self):
        self.assertTrue(settings.DEPLOYS.search("run: wrangler deploy"))


if __name__ == "__main__":
    unittest.main()
