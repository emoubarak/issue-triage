"""An issue carrying a label of [loop] skip_labels is never given to the agent."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common  # noqa: F401  (sets the test configuration and the import path)
import config
import estimate
import triage


def cfg(*labels):
    c = config.load()
    return {**c, "loop": {**c["loop"], "skip_labels": list(labels)}}


class SkipLabels(unittest.TestCase):
    def test_listed_label(self):
        with mock.patch.object(config, "load", return_value=cfg("private-data")):
            self.assertEqual(estimate.skip_label("title\nlabels: bug, private-data\n\nbody"), "private-data")
            self.assertEqual(estimate.skip_label("title\nlabels: bug\n\nbody"), "")
            self.assertEqual(estimate.skip_label("title\nlabels: none\n\nbody"), "")

    def test_skip_label_skips_model_call(self):
        with tempfile.TemporaryDirectory() as folder, \
             mock.patch.object(config, "load", return_value=cfg("private-data")), \
             mock.patch.object(estimate, "ask") as mock_ask:
            run = Path(folder)
            out_path = run / "effort.jsonl"
            result = {"n": 42, "title": "Secret bug", "verdict": {"verdict": "not_started"}}
            ctx = "# Issue #42: Secret bug\nlabels: bug, private-data\n\nbody"
            with out_path.open("w") as out:
                estimate.estimate("acme/shop", result, run, ctx, out, [])
            mock_ask.assert_not_called()
            saved = json.loads((run / "42.effort.json").read_text())
            self.assertFalse(saved["agent_ready"])
            self.assertEqual(saved["reason"], "label private-data")

    def test_compact_dossier_trims_commit_diffs_only_when_large(self):
        small = "# Issue #1\n\n## Commit abc\nline1\nline2\nline3\ndiff line"
        self.assertEqual(estimate.compact_dossier(small, max_chars=500), small)
        big_diff = "x" * 1000
        large = (f"# Issue #1\n\n## Commit abc\ncommit abc\nAuthor\nSubject\n{big_diff}\n\n"
                 "## Identifiers named in the issue\n- `foo`: 1 occurrence(s)\n\n"
                 "## Pull requests still open\nnone")
        compacted = estimate.compact_dossier(large, max_chars=500)
        self.assertIn("[diff omitted]", compacted)
        self.assertIn("## Identifiers named in the issue", compacted)
        self.assertIn("## Pull requests still open", compacted)
        self.assertNotIn(big_diff, compacted)

    def test_triage_cached_calls_once_per_key(self):
        cache, calls = {}, 0

        def build():
            nonlocal calls
            calls += 1
            return ["a", "b"]

        self.assertEqual(triage._cached(cache, None, ("prs", "acme/shop"), build), ["a", "b"])
        self.assertEqual(triage._cached(cache, None, ("prs", "acme/shop"), build), ["a", "b"])
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
