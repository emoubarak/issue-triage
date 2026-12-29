"""Tickets, reviews, discovery, closing and runs against the fake GitHub, ported from the French fork."""
import argparse
import json
import os
import subprocess
import sys
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import config
import engine
import triage
from loop import agent, fix, review, run, settings, state
from test_loop import BROKEN, FIXED, TEST, World, git

URL = "https://github.com/acme/shop/pull/1"
NOT_REVIEWED = {("pr", "merge"), ("pr", "close")}


class Tickets(World):
    def scripted(self, *runs):
        """An agent that plays one (code, test) per run and records the briefs it received."""
        script = self.tmp / "agent.py"
        script.write_text("import json, sys\nfrom pathlib import Path\n"
                          f"log = Path({str(self.tmp / 'briefs.json')!r})\n"
                          "seen = json.loads(log.read_text()) if log.exists() else []\n"
                          "seen.append(sys.stdin.read()); log.write_text(json.dumps(seen))\n"
                          f"code, test = {list(runs)!r}[min(len(seen), {len(runs)}) - 1]\n"
                          "Path('calc.py').write_text(code); Path('test_add.py').write_text(test)\n")

    def briefs(self):
        return json.loads((self.tmp / "briefs.json").read_text())

    def test_refusal_goes_back_once_with_reasons_and_diff(self):
        self.scripted((BROKEN + "# x\n", TEST), (FIXED, TEST))
        r = self.one_ticket()
        self.assertEqual((r["status"], r["chances"]), ("ready", 1), r)
        self.assertIn("test failing", r["first"][0])
        self.assertIn("A first attempt was refused", self.briefs()[1])

    def test_review_refusal_goes_back_too_and_never_a_third_time(self):
        self.scripted((FIXED, TEST))
        r = self.one_ticket({"blocking": ["regression"], "remarks": []})
        self.assertEqual((r["status"], len(self.briefs())), ("rejected", 2))

    def test_guardrail_refusal_gets_no_second_chance(self):
        config.load()["loop"]["max_code_lines"] = 0
        self.scripted((FIXED, TEST))
        self.assertEqual((self.one_ticket()["status"], len(self.briefs())), ("rejected", 1))

    def test_generated_file_refused_before_the_agent(self):
        (self.clone / "calc.py").write_text("# GENERATED, do not edit\n" + BROKEN)
        git(self.clone, "commit", "-qam", "gen")
        git(self.clone, "push", "-q")
        self.scripted((FIXED, TEST))
        r = self.one_ticket()
        self.assertIn("generated", r["reasons"][0])
        self.assertFalse((self.tmp / "briefs.json").exists())

    def test_kept_diff_reused_after_a_failed_review_call(self):
        self.scripted((FIXED, TEST))
        with mock.patch.object(triage, "ask", side_effect=ConnectionError("502")):
            r = fix.ticket(settings.repositories(), state.candidates({}, settings.repositories())[0])
        self.assertEqual((r["status"], r["step"], r["transient"]), ("error", "review", True), r)
        state.save("acme/shop#1", r)
        again = self.retry(r)
        self.assertEqual((again["status"], again["reused"], len(self.briefs())), ("ready", True, 1), again)

    def retry(self, prev):
        repos = settings.repositories()
        with mock.patch.object(triage, "ask", lambda *a: ({"blocking": [], "remarks": []}, {}, "m")):
            return fix.ticket(repos, state.estimates()[("acme/shop", 1)], prev=prev)

    def test_base_that_moved_on_its_files_means_a_new_run(self):
        self.scripted((FIXED, TEST))
        r = self.one_ticket()
        (self.clone / "calc.py").write_text(BROKEN + "# moved\n")
        git(self.clone, "commit", "-qam", "moved")
        git(self.clone, "push", "-q")
        self.retry({**r, "status": "error"})
        self.assertEqual(len(self.briefs()), 2)

    def test_model_cut_during_the_run_is_not_a_rejection(self):
        config.load()["loop"]["fix"]["command"] = [sys.executable, "-c", "import sys; sys.exit('429 overloaded')"]
        r = self.one_ticket()
        self.assertEqual(r["status"], "error")
        self.assertIn("unavailable", r)
        self.assertNotIn("chances", r)

    def test_no_agent_configured(self):
        config.load()["loop"]["fix"]["type"] = ""
        self.assertIn("no fix agent", self.one_ticket()["unavailable"])

    def test_error_before_the_agent_keeps_the_diff(self):
        self.scripted((FIXED, TEST))
        r = self.one_ticket()
        self.world(fail=["issue view"])
        out = self.retry({**r, "status": "error"})
        self.assertEqual((out["step"], out["agent"]), ("ticket", r["agent"]))

    def test_an_open_pull_request_is_kept_and_a_lost_answer_is_found_again(self):
        self.allow("push", "pr", "label")
        r = self.one_ticket()
        before = git(self.bare, "rev-parse", r["pr"] and "agent/1-add-returns-the-wrong-sum")
        url = fix.open_pr("acme/shop", str(self.clone), 1, "add returns the wrong sum",
                          agent.report(r["agent"])[1], "body")
        self.assertEqual(url, r["pr"])
        self.assertEqual(git(self.bare, "rev-parse", "agent/1-add-returns-the-wrong-sum"), before)


class Reviews(World):
    def reviewer(self, **answer):
        full = {"verdict": "merge", "summary": "s", "reasons": [], "changes": "", "real_send": False,
                "send_detail": "", "checks": [], **answer}
        return self.printing(json.dumps(full))

    def printing(self, text):
        return {"type": "command", "command": [sys.executable, "-c", f"print({text!r})"], "name": "r"}

    def failing(self, message):
        return {"type": "command", "command": [sys.executable, "-c", f"import sys; sys.exit({message!r})"]}

    def opened(self, first, second=None):
        self.agent(FIXED, TEST, reviewers={"first": first, "second": second or {}})
        self.allow("push", "pr", "label")
        self.assertEqual(self.one_ticket()["status"], "pr")
        self.allow("comment", "merge", "close")

    def passes(self):
        review.review_all(settings.repositories(), say=lambda m: None)
        return review.records().get(URL) or {}

    def ticket_status(self):
        return state.load()["acme/shop#1"]["status"]

    def repo_setting(self, **extra):
        (self.tmp / "home" / "repos.json").write_text(json.dumps(
            {"acme/shop": {"dir": str(self.clone), "test": "", **extra}}))

    def test_three_verdicts_and_text_around_the_json(self):
        answer = {"verdict": "merge", "summary": "", "reasons": [], "changes": "", "checks": [], "real_send": False}
        self.assertEqual(review.parse(f"Here:\n```json\n{json.dumps(answer)}\n```", review.FIRST_VERDICTS, False), answer)
        self.assertIsNone(review.parse("no", review.FIRST_VERDICTS, False))
        del answer["real_send"]
        self.assertTrue(review.parse(json.dumps(answer), review.FIRST_VERDICTS, False)["real_send"])
        self.assertIsNone(review.parse(json.dumps(answer), review.FIRST_VERDICTS, True))

    def test_the_first_review_alone_does_not_wake_the_second(self):
        self.opened(self.reviewer(), self.failing("must not run"))
        r = self.passes()
        self.assertEqual((r["final"], self.ticket_status()), ("merge", "merged"))
        self.assertNotIn("second", r)

    def test_unreadable_and_human_go_to_the_second(self):
        for first in (self.printing("nonsense"), self.reviewer(verdict="human")):
            with self.subTest(first=first["command"][-1][:30]):
                review.records_file().unlink(missing_ok=True)
                self.world(prs=[])
                state.path().unlink(missing_ok=True)
                subprocess.run(["git", "-C", str(self.bare), "update-ref", "-d",
                                "refs/heads/agent/1-add-returns-the-wrong-sum"], check=True)
                self.opened(first, self.reviewer())
                self.assertIn("second", self.passes())
                for name in [k for k in os.environ if k.startswith("ISSUE_TRIAGE_ALLOW_")]:
                    del os.environ[name]

    def test_size_manual_merge_and_sensitive_file_need_the_second(self):
        self.opened(self.reviewer(), self.reviewer())
        self.repo_setting(manual_merge=True)
        r = self.passes()
        self.assertIn("second", r)
        self.assertEqual(self.ticket_status(), "merged")

    def test_hard_safeguards_hold_even_against_the_second(self):
        self.opened(self.reviewer(), self.reviewer())
        self.world(view={"statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]})
        self.passes()
        self.assertEqual(self.ticket_status(), "changes")
        self.assertNotIn(("pr", "merge"), self.written())

    def test_check_already_red_on_the_base_does_not_block(self):
        self.opened(self.reviewer(), self.reviewer())
        self.world(view={"statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]},
                   base_checks=[{"name": "ci", "status": "completed", "conclusion": "failure"}])
        self.passes()
        self.assertEqual(self.ticket_status(), "merged")
        self.assertIn(("pr", "merge"), self.written())

    def test_checks_still_running_waits(self):
        self.opened(self.reviewer())
        self.world(view={"statusCheckRollup": [{"name": "ci", "status": "IN_PROGRESS"}]})
        r = self.passes()
        self.assertGreater(r["after"], time.time())
        self.assertEqual(self.ticket_status(), "pr")

    def test_never_and_go_label_are_left_alone(self):
        self.opened(self.reviewer())
        config.load()["loop"]["never"] = ["acme/shop"]
        self.passes()
        config.load()["loop"]["never"] = []
        self.world(prs=[{**json.loads((self.tmp / "world.json").read_text())["prs"][0],
                         "labels": [{"name": "agent-local"}, {"name": "needs-go"}]}])
        self.assertEqual(review.to_review(settings.repositories()), [])
        self.assertNotIn(("pr", "merge"), self.written())

    def test_a_human_comment_is_read_by_the_second_and_forbids_a_rework(self):
        self.opened(self.reviewer(verdict="changes", changes="x"), self.reviewer(verdict="changes", changes="x"))
        self.world(view={"comments": [{"author": {"login": "bob"}, "body": "wait"}]})
        r = self.passes()
        self.assertIn("second", r)
        self.assertEqual(self.ticket_status(), "changes")      # the second reviewer may still ask: commits are ours

    def test_hand_commit_may_merge_but_is_never_pushed_over(self):
        self.opened(self.reviewer(), self.reviewer(verdict="changes", changes="x"))
        self.world(view={"commits": [{"messageHeadline": "by hand", "messageBody": ""}]})
        self.passes()
        self.assertEqual(self.ticket_status(), "abandoned")
        closes = [json.loads(x) for x in (self.tmp / "calls.jsonl").read_text().splitlines()
                  if json.loads(x)[:2] == ["pr", "close"]]
        self.assertNotIn("--delete-branch", closes[0])

    def test_changes_go_back_once_then_the_second_decides(self):
        self.opened(self.reviewer(verdict="changes", changes="rename it"), self.reviewer(verdict="abandon"))
        self.passes()
        self.assertEqual((self.ticket_status(), state.load()["acme/shop#1"]["changes"]), ("changes", "rename it"))
        state.save("acme/shop#1", {**state.load()["acme/shop#1"], "status": "pr", "chances": 1})
        review.records_file().unlink()
        self.passes()
        self.assertEqual(self.ticket_status(), "abandoned")

    def test_second_abandon_leaves_the_loop(self):
        self.opened(self.reviewer(verdict="human"), self.reviewer(verdict="abandon", reasons=["wrong"]))
        state.save("acme/shop#1", {**state.load()["acme/shop#1"], "abandons": 1})
        self.passes()
        self.assertTrue(state.load()["acme/shop#1"]["abandon_final"])
        self.assertIn(("issue", "comment"), self.written())

    def test_abandon_issue_comment_does_not_list_approval_findings(self):
        self.opened(self.reviewer(),
                    self.reviewer(verdict="merge", reasons=["the diff adds padding-bottom:16px to .fbody"]))
        state.save("acme/shop#1", {**state.load()["acme/shop#1"], "chances": 1, "abandons": 1})
        self.world(view={"statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]})
        self.passes()
        self.assertEqual(self.ticket_status(), "abandoned")
        calls = [json.loads(x) for x in (self.tmp / "calls.jsonl").read_text().splitlines()]
        body = next(c[c.index("--body") + 1] for c in calls if c[:2] == ["issue", "comment"])
        self.assertIn("without merging it", body)
        self.assertIn("GitHub check not green", body)
        self.assertNotIn("padding-bottom:16px", body)

    def test_failed_reviews_are_counted_then_escalated_limits_are_not(self):
        self.opened(self.failing("429 usage limit"))
        with mock.patch.object(review, "_notify"):
            self.assertEqual(self.passes()["first_failures"], 0)
        review.records_file().unlink()
        review.health_file().unlink(missing_ok=True)
        config.load()["loop"]["review"]["first"] = self.failing("broken")
        self.assertEqual(self.passes()["first_failures"], 1)
        review.keep(URL, {**review.records()[URL], "after": 0})
        self.passes()
        self.assertEqual(self.ticket_status(), "needs_go")      # no second reviewer: a human

    def test_usage_limit_waits_for_reset_and_alerts_once(self):
        self.opened(self.failing("Individual quota reached. Resets in 45h54m2s"))
        now = time.time()
        with mock.patch.object(review, "_notify") as notify:
            rec = self.passes()
            self.assertEqual(rec.get("first_failures"), 0)
            self.assertGreaterEqual(rec.get("after"), now + 45 * 3600 + 54 * 60 + 2 + engine.RESET_MARGIN - 2)
            self.assertEqual(notify.call_count, 1)
            self.assertIn("usage limit", notify.call_args.args[0])
            config.load()["loop"]["review"]["first"] = self.failing("must not run")
            again = self.passes()
            self.assertEqual(again.get("after"), rec.get("after"))
            self.assertEqual(notify.call_count, 1)

    def test_ten_prs_deferred_for_24h_alert_and_do_not_block_the_ceiling(self):
        self.opened(self.failing("Individual quota reached. Resets in 45h54m2s"))
        world = json.loads((self.tmp / "world.json").read_text())
        base = next(p for p in world["prs"] if p["state"] == "OPEN")
        for i in range(2, 11):
            world["prs"].append({**base, "url": f"https://github.com/acme/shop/pull/{i}"})
        (self.tmp / "world.json").write_text(json.dumps(world))
        now = time.time()
        with mock.patch.object(review, "_notify") as notify:
            self.passes()
            self.assertEqual(notify.call_count, 1)
            self.assertEqual(run.open_count(settings.repositories()), 0)
            with mock.patch("time.time", return_value=now + 24 * 3600):
                self.assertEqual(run.open_count(settings.repositories()), 0)
                self.passes()
            self.assertEqual(notify.call_count, 1)
        with mock.patch("time.time", return_value=now + 46 * 3600):
            self.assertEqual(run.open_count(settings.repositories()), 10)

    def test_fallback_reviewer(self):
        self.opened({**self.failing("429 usage limit"), "fallback": self.reviewer()})
        self.passes()
        self.assertEqual(self.ticket_status(), "merged")

    def test_head_moved_during_the_review_does_nothing(self):
        self.opened(self.reviewer())
        real = review.fresh

        def moved(url, head):
            self.world(view={"headRefOid": "0" * 40})
            return real(url, head)
        with mock.patch.object(review, "fresh", moved):
            self.passes()
        self.assertFalse(NOT_REVIEWED & set(self.written()))

    def test_merge_refused_goes_to_the_second_then_changes(self):
        self.opened(self.reviewer(), self.reviewer())
        self.world(fail=["pr merge"])
        self.passes()
        self.assertEqual(self.ticket_status(), "changes")

    def test_dry_review_then_applied_without_asking_again(self):
        self.opened(self.reviewer())
        review.review_all(settings.repositories(), say=lambda m: None, dry=True)
        self.assertNotIn("action", review.records()[URL])
        config.load()["loop"]["review"]["first"] = self.failing("must not run")
        self.passes()
        self.assertEqual(self.ticket_status(), "merged")

    def test_escalation_from_the_loop_skips_the_first(self):
        self.opened(self.failing("must not run"), self.reviewer())
        review.escalate(URL, "second attempt failed")
        self.passes()
        self.assertEqual(self.ticket_status(), "merged")

    def test_closed_issue_while_changes_awaited_closes_the_pull_request(self):
        self.opened(self.reviewer())
        prev = {"status": "changes", "changes": "x", "pr": URL}
        run.follow_up({"status": "already_closed"}, prev, run.Report("t"), False)
        self.assertIn(("pr", "close"), self.written())

    def test_closed_pull_request_is_never_redone(self):
        self.opened(self.reviewer())
        self.world(prs=[{**json.loads((self.tmp / "world.json").read_text())["prs"][0], "state": "CLOSED"}])
        r = self.one_ticket_from({"status": "changes", "changes": "x", "pr": URL})
        self.assertEqual(r["status"], "pr_closed")

    def test_rework_pushes_on_the_same_pull_request(self):
        self.opened(self.reviewer(verdict="changes", changes="add a docstring"))
        self.passes()
        self.agent(FIXED + "# documented\n", TEST)
        r = self.one_ticket_from(state.load()["acme/shop#1"])
        self.assertEqual((r["status"], r["pr"]), ("pr", URL), r)
        self.assertEqual([c for c in self.written() if c == ("pr", "create")], [("pr", "create")])

    def one_ticket_from(self, prev):
        with mock.patch.object(triage, "ask", lambda *a: ({"blocking": [], "remarks": []}, {}, "m")):
            return fix.ticket(settings.repositories(), state.estimates()[("acme/shop", 1)], prev=prev)


class Discovery(World):
    def found(self, **repo):
        config.load()["loop"].update(discover=True, clone_root=str(self.tmp / "src"))
        self.world(repos=[{"nameWithOwner": "acme/new", "isFork": False, "isEmpty": False, "visibility": "PRIVATE",
                           **repo}])
        dest = self.tmp / "src" / "acme" / "new"
        if not dest.exists():
            subprocess.run(["git", "clone", "-q", str(self.bare), str(dest)], check=True)
        return settings.discover(lambda m: None)

    def test_only_new_private_repositories_once(self):
        for bad in ({"visibility": "PUBLIC"}, {"isFork": True}, {"isEmpty": True}):
            self.assertEqual(self.found(**bad), [], bad)
        config.load()["loop"]["exclude_orgs"] = ["acme"]
        self.assertEqual(self.found(), [])
        config.load()["loop"]["exclude_orgs"] = []
        self.assertEqual(self.found(), ["acme/new"])
        self.assertEqual(self.found(), [])
        self.assertIn("acme/new", settings.repositories())

    def test_hand_written_entry_wins_and_off_without_setting(self):
        settings.files()[1].parent.mkdir(parents=True, exist_ok=True)
        settings.files()[1].write_text(json.dumps({"acme/shop": {"dir": "elsewhere"}}))
        self.assertEqual(settings.repositories()["acme/shop"]["dir"], str(self.clone))
        config.load()["loop"]["discover"] = False
        self.assertEqual(settings.discover(print), [])

    def test_switch_beats_rules_and_hidden_stays_out(self):
        loop = config.load()["loop"]
        loop.update(exclude_repos=["acme/shop"], choices_file="c.json")
        choices = self.tmp / "home" / "c.json"
        choices.write_text(json.dumps({"loop": {"on": ["acme/shop"]}}))
        self.assertIsNone(settings.excluded("acme/shop"))
        choices.write_text(json.dumps({"hide": {"owners": ["acme"]}}))
        self.assertTrue(settings.outside("acme/shop"))

    def test_guessed_test_command(self):
        self.assertEqual(settings.guess_test(str(self.clone)), "")
        (self.clone / "test_x.py").write_text("def test_x():\n    pass\n")
        git(self.clone, "add", "-A")
        self.assertIn("pytest", settings.guess_test(str(self.clone)))


class Closing(World):
    def triaged(self):
        folder = config.runs_dir() / "2026-01-01-acme_shop"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "9.json").write_text(json.dumps(
            {"n": 9, "closable": True, "verdict": {"verdict": "done", "close_score": 95}}))

    def test_closes_once_and_records_it(self):
        self.triaged()
        self.assertEqual(run.close_done(settings.repositories(), lambda m: None, False), [])   # switch off
        self.allow("close", "comment")
        self.assertEqual(run.close_done(settings.repositories(), lambda m: None, True), [])    # dry
        self.assertEqual(run.close_done(settings.repositories(), lambda m: None, False), ["acme/shop#9"])
        self.assertEqual(state.load()["acme/shop#9"]["status"], "closed_triage")

    def test_modified_since_or_finished_is_not_closed(self):
        self.triaged()
        self.allow("close")
        self.world(updated="2100-01-01T00:00:00Z")
        self.assertEqual(run.close_done(settings.repositories(), lambda m: None, False), [])
        self.world(updated="2000-01-01T00:00:00Z")
        state.save("acme/shop#9", {"status": "needs_go"})
        self.assertEqual(run.close_done(settings.repositories(), lambda m: None, False), [])


class Runs(World):
    def options(self, **kw):
        base = dict(duration=1, max_open=10, entry_every=60, gap=0, max=12, until="23:59", dry=False, no_entry=True,
                    no_review=True)
        return argparse.Namespace(**{**base, **kw})

    def go(self, records, **kw):
        """A continuous run whose tickets come out as `records`, without sleeping."""
        queue = iter(records)
        clock = [time.time()]

        def tick():
            clock[0] += 30
            return clock[0]
        with mock.patch.object(run, "handle", lambda *a: (dict(next(queue)), None)), \
                mock.patch.object(run.time, "sleep", lambda s: None), mock.patch.object(run.time, "time", tick):
            return run.continuous(settings.repositories(), self.options(duration=3000, **kw))

    def test_three_persistent_errors_stop_and_rest(self):
        error = {"status": "error", "transient": False}
        self.assertEqual(self.go([error] * 3), 1)
        with mock.patch.object(run, "handle", side_effect=AssertionError("must rest")):
            self.assertEqual(run.continuous(settings.repositories(), self.options()), 0)

    def test_ceiling_waits(self):
        self.world(prs=[{"url": URL, "state": "OPEN", "headRefName": "main", "labels": []}])
        with mock.patch.object(run, "open_count", lambda r: 10):
            self.assertEqual(self.go([]), 0)
        self.assertIn("ceiling", (config.runs_dir() / f"loop-{date.today()}.md").read_text())

    def test_nothing_to_do_writes_no_report(self):
        (config.runs_dir() / "effort-2026-01-01.jsonl").unlink()
        self.assertEqual(self.go([]), 0)
        self.assertEqual(list(config.runs_dir().glob("loop-*.md")), [])

    def test_pause_and_busy_lock_launch_nothing(self):
        config.load()["loop"]["pause_command"] = ["true"]
        self.assertEqual(self.go([]), 0)
        config.load()["loop"]["pause_command"] = []
        config.load()["loop"]["busy_lock"] = "weekly.lock"
        with open(self.tmp / "home" / "weekly.lock", "a") as held:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertTrue(run.busy())
            self.assertEqual(self.go([]), 0)

    def test_pause_stops_a_wait(self):
        config.load()["loop"]["pause_command"] = ["sh", "-c", "echo paused by me"]
        self.assertEqual(run.cut_reason(), "paused by me")

    def test_night_pass_retries_transient_errors_and_adds_a_section(self):
        results = iter([{"status": "error", "transient": True}, {"status": "pr", "pr": URL}])
        with mock.patch.object(run, "handle", lambda *a: (next(results), None)), \
                mock.patch.object(run.retry, "services_ready", lambda s: True), \
                mock.patch.object(run.time, "sleep", lambda s: None):
            run.one_pass(settings.repositories(), self.options())
            run.one_pass(settings.repositories(), self.options(until="23:59", max=0))
        report = (config.runs_dir() / f"loop-{date.today()}.md").read_text()
        self.assertIn("Second pass", report)
        self.assertEqual(report.count("## Run of"), 2)

    def test_entry_takes_changed_issues_and_keeps_the_ones_not_estimated(self):
        self.world(issues=[{"number": 1, "updatedAt": "2100-01-01T00:00:00Z"}])
        launched = []

        class Process:
            def __init__(self, argv, **kw):
                launched.append(Path(argv[1]).name)
                self.returncode, self.pid = (1 if "estimate" in argv[1] else 0), 0

            def poll(self):
                return 0
        with mock.patch.object(run.subprocess, "Popen", Process), \
                mock.patch.object(run.retry, "sh", lambda *a, **k: json.dumps(
                    [{"number": 1, "updatedAt": "2100-01-01T00:00:00Z"}])):
            run.entry({"acme/shop": {"dir": str(self.clone)}}, {}, lambda m: None, time.time() + 60, lambda: "")
        self.assertEqual(launched, ["triage.py", "estimate.py"])
        self.assertEqual(json.loads((config.runs_dir() / "entry-waiting.json").read_text()), ["acme/shop#1"])


if __name__ == "__main__":
    unittest.main()
