"""Tests for model chains, fallback routing, per-repo modes (auto-merge / pr-only), base_branch, public opt-in,
wrong_repo filtering, and external PR pre-review."""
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
import engine  # noqa: E402
from loop import chain, external, review, settings, state, tools  # noqa: E402


class ChainAndModesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.choices = self.home / "data.json"
        self.cfg_path = self.home / "config.toml"
        self.cfg_path.write_text(
            f'[loop]\nchoices_file = "{self.choices}"\n'
            'fix_chain = "local:local-model, opencode-go/muse-ember-1.1#high, openrouter/deepseek-flash-latest"\n'
            'review_first_chain = "opencode-go/deepseek-v4.1-flash, openrouter/deepseek-flash-latest"\n'
            'review_second_chain = "opencode-go/glm-5.4, agy:gemini-4-carbon-medium"\n'
            'frontier_daily_limit = 2\n'
            'allow_public_opted_in = true\n'
        )
        self.env = mock.patch.dict(os.environ, {
            "AGENT_LOOP_CONFIG": str(self.cfg_path),
            "AGENT_LOOP_HOME": str(self.home),
            "AGENT_LOOP_ALLOW_PUBLIC": "1",
        })
        self.env.start()
        config.load.cache_clear()

    def tearDown(self):
        self.env.stop()
        config.load.cache_clear()
        self.tmp.cleanup()

    def test_parse_chain_entries(self):
        entries = chain.parse("local:local-model, opencode-go/muse-ember-1.1#high, agy:gemini-4-carbon:medium")
        self.assertEqual([e["kind"] for e in entries], ["local", "opencode", "agy"])
        self.assertEqual(entries[0]["model"], "local-model")
        self.assertEqual(entries[1]["model"], "opencode-go/muse-ember-1.1#high")
        self.assertEqual(entries[2]["model"], "gemini-4-carbon")
        self.assertEqual(entries[2]["thinking"], "medium")

    def test_claude_entries_get_file_tools_only(self):
        entry, = chain.parse("claude:claude-sonnet-5-6:high")
        self.assertEqual((entry["kind"], entry["model"], entry["thinking"]), ("claude", "claude-sonnet-5-6", "high"))
        fix = chain.fix_command_spec(entry, str(self.home))["command"]
        self.assertIn("--restricted", fix)
        self.assertNotIn("Bash", fix[fix.index("--tools") + 1])
        self.assertEqual(chain.reviewer_spec(entry)["command"][1:], ["claude-sonnet-5-6", "high"])

    def test_a_model_reviews_its_own_fix_only_after_every_other_one(self):
        names = lambda entries: [chain.entry_name(e) for e in entries]   # noqa: E731
        muse, grok, sonnet = "opencode-go/muse-ember-1.1#high", "grok:grok-4.7", "claude:claude-sonnet-5-6"
        entries = chain.parse(f"{muse}, {grok}:high, {sonnet}:high")
        self.assertEqual(names(chain.author_last(entries, sonnet)), [muse, grok, sonnet])
        self.assertEqual(names(chain.author_last(entries, grok)), [muse, sonnet, grok])
        self.assertEqual(names(chain.author_last(entries, "opencode-go/muse-ember-1.1")), [grok, sonnet, muse])
        self.assertEqual(chain.author_last(entries, None), entries)
        self.assertEqual(chain.author_last(entries[1:2], grok), entries[1:2])
        gemini = chain.parse("agy:gemini-4-carbon-high, claude:claude-sonnet-5-6:high")
        self.assertEqual(names(chain.author_last(gemini, "agy:gemini-4-carbon-medium")), [sonnet, "agy:gemini-4-carbon-high"])

    def test_the_author_still_reviews_when_the_others_are_out_of_quota(self):
        entries = chain.author_last(chain.parse("grok:grok-4.7:high, claude:claude-sonnet-5-6:high"),
                                    "claude:claude-sonnet-5-6")
        asked = []

        def ask(spec, *_, **__):
            asked.append(spec["name"])
            if spec["name"].startswith("grok:"):
                raise engine.EngineError("API error (status 402 Payment Required): usage balance exhausted", limit=True)
            return "{}"
        with mock.patch.object(engine, "ask", ask):
            _, who = review.ask_reviewer(chain.chain_to_reviewer(entries), "s", "m", ("merge",), str(self.home), True)
        self.assertEqual(asked, ["grok:grok-4.7", "claude:claude-sonnet-5-6"])
        self.assertEqual(who, "claude:claude-sonnet-5-6")

    def test_codex_grok_and_agy_entries_read_for_a_review_and_write_for_a_fix(self):
        for name in ("codex:gpt-6.2-sol", "grok:grok-4.7", "agy:gemini-4-carbon"):
            entry, = chain.parse(name + ":medium")
            self.assertTrue(chain.ENTRY_RX.match(entry["raw"]))
            self.assertEqual(chain.entry_name(entry), name)
            for mode, spec in (("review", chain.reviewer_spec(entry)), ("fix", chain.fix_command_spec(entry, "/w"))):
                self.assertTrue(spec["command"][0].endswith(f"/{entry['kind']}_agent.py"))
                self.assertEqual(spec["command"][1:], [mode, entry["model"], "medium"])
                self.assertEqual(spec["name"], name)

    def test_select_fix_entries_routes_by_difficulty_and_daily_cap(self):
        easy = chain.select_fix_entries("alice/tool", difficulty=2)
        self.assertEqual(easy[0]["kind"], "local")
        self.assertEqual(len(easy), 3)

        hard = chain.select_fix_entries("alice/tool", difficulty=4)
        self.assertEqual([e["kind"] for e in hard], ["opencode", "opencode"])

        # Exhaust daily frontier budget (limit = 2)
        chain.record_frontier()
        chain.record_frontier()
        self.assertFalse(chain.frontier_allowed())
        after_cap_easy = chain.select_fix_entries("alice/tool", difficulty=1)
        self.assertEqual([e["kind"] for e in after_cap_easy], ["local"])
        after_cap_hard = chain.select_fix_entries("alice/tool", difficulty=4)
        self.assertEqual(after_cap_hard, [])

    def test_hard_chain_and_one_step_up_after_a_failure(self):
        self.choices.write_text(json.dumps({"ui": {"loop": {
            "fix_chain": "local:m, claude:claude-haiku-5-5:low", "fix_hard_chain": "p/strong, p/stronger"}}}))

        def names(**kw):
            return [chain.entry_name(e) or "local" for e in chain.select_fix_entries("alice/tool", **kw)]

        self.assertEqual(names(difficulty=1), ["local", "claude:claude-haiku-5-5"])
        self.assertEqual(names(difficulty=3), ["p/strong", "p/stronger"])
        self.assertEqual(names(difficulty=1, skip_local=True, after="claude:claude-haiku-5-5"), ["p/strong", "p/stronger"])
        self.assertEqual(names(difficulty=4, after="p/strong"), ["p/stronger"])
        self.assertEqual(names(difficulty=4, after="p/stronger"), ["p/stronger"])
        # an easy ticket that already climbed to the hard chain never goes back down
        self.assertEqual(names(difficulty=1, skip_local=True, after="p/strong"), ["p/stronger"])
        self.choices.write_text(json.dumps({"ui": {"loop": {"fix_chain": "local:m", "fix_hard_chain": "p/strong"}}}))
        self.assertEqual(names(difficulty=1, skip_local=True, after="local-model"), ["p/strong"])
        self.assertEqual(names(difficulty=1, skip_local=True), ["local"])   # busy, nothing failed: wait for it

    def test_chain_to_reviewer_nests_fallbacks(self):
        first, second = chain.review_chains("alice/tool")
        spec1 = chain.chain_to_reviewer(first)
        self.assertEqual(spec1["name"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(spec1["fallback"]["name"], "openrouter/deepseek-flash-latest")

        spec2 = chain.chain_to_reviewer(second)
        self.assertEqual(spec2["name"], "opencode-go/glm-5.4")
        self.assertEqual(spec2["fallback"]["name"], "agy:gemini-4-carbon-medium")

    def test_pr_only_mode_and_base_branch_from_choices(self):
        self.choices.write_text(json.dumps({
            "ui": {
                "loop": {
                    "on": ["alice/tool"],
                    "off": [],
                    "repos": {
                        "acme-org/app": {
                            "mode": "pr-only",
                            "base_branch": "develop",
                            "ready_only": True,
                            "max_open": 2,
                        }
                    },
                }
            }
        }))
        self.assertEqual(settings.repo_mode("acme-org/app"), "pr-only")
        self.assertEqual(settings.base_branch("acme-org/app"), "develop")
        self.assertTrue(settings.ready_only("acme-org/app"))
        self.assertEqual(settings.repo_max_open("acme-org/app"), 2)
        self.assertTrue(settings.is_public_opted_in("alice/tool"))
        self.assertFalse(settings.is_public_opted_in("alice/unlisted"))

        # Safeguards must hold pr-only repos from auto-merge
        view = {"labels": [], "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "statusCheckRollup": [], "commits": [{"messageBody": "Written by agent-loop"}],
                "comments": [], "reviews": []}
        g = review.safeguards("acme-org/app", {}, view, "", {"green": True, "proof": {"ok": True, "measured": True}}, {})
        self.assertTrue(any("pr-only" in x for x in g["hold"]))

    def test_candidates_wrong_repo_and_frontier_difficulty_4(self):
        self.choices.write_text(json.dumps({
            "ui": {
                "loop": {
                    "repos": {
                        "acme-org/app": {"mode": "pr-only", "base_branch": "develop", "ready_only": True}
                    }
                }
            }
        }))
        runs = config.runs_dir()
        runs.mkdir(parents=True, exist_ok=True)
        lines = [
            {"repo": "acme-org/tools", "n": 101, "title": "wrong", "agent_ready": False, "wrong_repo": True, "difficulty": 2},
            {"repo": "alice/tool", "n": 5, "title": "hard", "agent_ready": False, "difficulty": 4, "blockers": [], "verdict": "not_started"},
            {"repo": "acme-org/app", "n": 10, "title": "no ready", "agent_ready": True, "difficulty": 2, "labels": []},
            {"repo": "acme-org/app", "n": 11, "title": "has ready", "agent_ready": True, "difficulty": 2, "labels": ["ready"]},
        ]
        (runs / "effort-2026-12-26.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        repos = {
            "acme-org/tools": {"dir": "/tmp/a", "test": "ok"},
            "alice/tool": {"dir": "/tmp/b", "test": "ok"},
            "acme-org/app": {"dir": "/tmp/c", "test": "ok"},
        }
        counts = {}
        cands = state.candidates({}, repos, counts=counts)
        keys = [f"{c['repo']}#{c['n']}" for c in cands]
        self.assertEqual(keys, ["acme-org/app#11", "alice/tool#5"])
        self.assertEqual(counts.get("wrong repository"), 1)
        self.assertEqual(counts.get("waiting for label ready (pr-only mode)"), 1)

    def test_external_pr_parse_answer(self):
        raw = 'Some preamble {"verdict": "changes_requested", "summary": "Missing test", "findings": ["a.py:10"], "draft_reply": "Thanks!"}'
        ans = external.parse_answer(raw)
        self.assertEqual(ans["verdict"], "changes_requested")
        self.assertEqual(ans["findings"], ["a.py:10"])
        self.assertEqual(external.mode(), "private")

    def test_tools_graphify_ui_and_browser_profile(self):
        repo_dir = self.home / "repo"
        (repo_dir / "graphify-out").mkdir(parents=True)
        (repo_dir / "graphify-out" / "graph.json").write_text("{}")
        self.assertTrue(tools.has_graphify(repo_dir))
        self.assertTrue(tools.touches_ui(["src/index.html"]))
        self.assertFalse(tools.touches_ui(["src/main.py"]))

        self.choices.write_text(json.dumps({
            "ui": {
                "agents": {"acme-org/app": "main:staging-prof"},
                "loop": {"repos": {"acme-org/app": {"ui_check_cmd": "true", "staging_url": "https://test.example.com"}}}
            }
        }))
        self.assertEqual(tools.browser_profile("acme-org/app"), "staging-prof")
        res = tools.ui_verify("acme-org/app", str(repo_dir), {}, ["app.css"])
        self.assertTrue(res["ran"] and res["ok"])
        caps = tools.capabilities("acme-org/app", {"dir": str(repo_dir)})
        self.assertTrue(caps["graphify"])
        self.assertTrue(caps["ui_check"])
        self.assertEqual(caps["browser_profile"], "staging-prof")

    def test_public_issue_trusted_follows_repository_owner_rename(self):
        state = {"author": "mahdidaemon", "actor": "mahdidaemon"}

        def fake_sh(args, **_kwargs):
            if args[:3] == ["gh", "repo", "view"]:
                return "mahdidaemon\n"
            if args[:3] == ["gh", "issue", "view"]:
                return json.dumps({"author": {"login": state["author"]}, "labels": []})
            if args[:3] == ["gh", "api", "repos/old/tool/issues/4/events"]:
                return json.dumps([{"event": "labeled", "actor": {"login": state["actor"]},
                                    "label": {"name": "agent-ok"}}])
            raise AssertionError(args)

        with mock.patch.object(settings.retry, "sh", side_effect=fake_sh):
            # account renamed old -> mahdidaemon: the issue authored by the real owner is trusted
            self.assertTrue(settings.public_issue_trusted("old/tool", 4))
            # neither the owner's label nor another account's label: still trusted by the owner's label
            state.update(author="stranger")
            self.assertTrue(settings.public_issue_trusted("old/tool", 4))
            state.update(actor="stranger")
            self.assertFalse(settings.public_issue_trusted("old/tool", 4))


if __name__ == "__main__":
    unittest.main()
