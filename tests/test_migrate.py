"""Migration from the French fork's run folder, on made-up data."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import common
import config
import migrate_state


class Migrate(unittest.TestCase):
    def setUp(self):
        tmp = common.use_config(self)
        self.old = tmp / "old"
        (self.old / "2026-01-01-acme_shop").mkdir(parents=True)
        (self.old / "boucle-etat.json").write_text(json.dumps({
            "acme/shop#1": {"statut": "pr", "pr": "u", "pi": "id1", "quand": "2026-01-01T10:00"},
            "acme/shop#2": {"statut": "traite_01_01"},
            "acme/shop#3": {"statut": "ferme_trie"}}))
        (self.old / "difficulte-2026-01-01.jsonl").write_text(json.dumps(
            {"repo": "acme/shop", "n": 4, "agent_local": True, "difficulte": 2, "verdict": "partiel"}) + "\n")
        (self.old / "2026-01-01-acme_shop" / "4.json").write_text(json.dumps(
            {"n": 4, "fermable": True, "verdict": {"verdict": "fait", "score_fermeture": 90}}))
        (self.old / "relectures-sonnet.json").write_text(json.dumps(
            {"u": {"sha": "a", "avis": {"verdict": "fusionner", "envoi_reel": False, "verifications": []},
                   "opus": {"avis": {"verdict": "changements"}}, "action": "x"}}))

    def test_converted_and_source_untouched(self):
        before = {p: p.read_bytes() for p in self.old.rglob("*") if p.is_file()}
        migrate_state.main([str(self.old)])
        self.assertFalse(config.runs_dir().exists())                    # dry run by default
        migrate_state.main([str(self.old), "--apply"])
        runs = config.runs_dir()
        state = json.loads((runs / "loop-state.json").read_text())
        self.assertEqual([v["status"] for v in state.values()], ["pr", "handled_01_01", "closed_triage"])
        self.assertEqual(state["acme/shop#1"]["agent"], "id1")
        effort = json.loads((runs / "effort-2026-01-01.jsonl").read_text())
        self.assertEqual((effort["agent_ready"], effort["difficulty"], effort["verdict"]), (True, 2, "partial"))
        triage = json.loads((runs / "2026-01-01-acme_shop" / "4.json").read_text())
        self.assertEqual((triage["closable"], triage["verdict"]["verdict"], triage["verdict"]["close_score"]),
                         (True, "done", 90))
        review = json.loads((runs / "reviews.json").read_text())["u"]
        self.assertEqual((review["answer"]["verdict"], review["second"]["answer"]["verdict"]), ("merge", "changes"))
        self.assertIn("acme/shop#3", json.loads((runs / "closed.json").read_text()))
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertRaises(SystemExit, migrate_state.main, [str(self.old), "--apply"])   # never twice


if __name__ == "__main__":
    unittest.main()
