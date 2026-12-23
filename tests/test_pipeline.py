"""End to end, offline: run.sh on a synthetic repository, with a fake gh and a canned model (see demo.py)."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import demo


class Pipeline(unittest.TestCase):
    def test_full_pass(self):
        demo.Model.seen.clear()
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            console, queue = demo.run(tmp)
            results = tmp / "runs" / f"{date.today()}-acme_shop"
            one = json.loads((results / "1.json").read_text())
            dossier = (results / "1.dossier.md").read_text()
            effort = (tmp / "runs" / f"effort-{date.today()}.jsonl").read_text().splitlines()
        self.assertTrue(one["closable"])
        self.assertIn("Add price formatting (#1)", dossier)
        self.assertIn("`format_price`: 1 occurrence(s)", dossier)
        self.assertIn("`shop.py`: FILE PRESENT", dossier)
        self.assertIn("## To close (both passes agree) (1)", queue)
        self.assertIn("## To decide (the counter-argument says keep) (1)", queue)
        self.assertIn("## Not started (1)", queue)
        self.assertNotIn("Unclear or low score (", queue.split("\n", 3)[3])
        self.assertEqual([json.loads(line)["n"] for line in effort], [2])
        self.assertIn("CLOSABLE", console)


if __name__ == "__main__":
    unittest.main()
