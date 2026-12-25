"""An issue carrying a label of [loop] skip_labels is never given to the agent."""
import unittest
from unittest import mock

import common  # noqa: F401  (sets the test configuration and the import path)
import config
import estimate


def cfg(*labels):
    c = config.load()
    return {**c, "loop": {**c["loop"], "skip_labels": list(labels)}}


class SkipLabels(unittest.TestCase):
    def test_listed_label(self):
        with mock.patch.object(config, "load", return_value=cfg("private-data")):
            self.assertEqual(estimate.skip_label("title\nlabels: bug, private-data\n\nbody"), "private-data")
            self.assertEqual(estimate.skip_label("title\nlabels: bug\n\nbody"), "")
            self.assertEqual(estimate.skip_label("title\nlabels: none\n\nbody"), "")


if __name__ == "__main__":
    unittest.main()
