"""Similar-issues index: incremental update, neighbours, fallback when the embedding endpoint is down."""
import contextlib
import io
import unittest
from array import array
from datetime import datetime, timedelta, timezone
from unittest import mock

from common import use_config
import similar

WORDS = ["button", "latency", "mail", "invoice", "audio", "chart"]


def ticket(repo, n, title, body="", state="open", updated="2026-12-01T10:00:00Z", closed=None):
    return {"number": n, "title": title, "body": body, "state": state, "updatedAt": updated,
            "closedAt": closed or "0001-01-01T00:00:00Z", "repository": {"nameWithOwner": repo},
            "url": f"https://github.com/{repo}/issues/{n}"}


def down(_):
    raise similar.Unavailable("down")


class Base(unittest.TestCase):
    def setUp(self):
        use_config(self, github={"owners": ["o"]}, embeddings={"url": "http://unused/v1"})
        self.embedded = 0
        self.patch_embed(self.fake_embed)
        self.db = similar.open_db()
        self.addCleanup(self.db.close)
        self.tickets = []

    def patch_embed(self, function):
        patch = mock.patch.object(similar, "embed", function)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_embed(self, texts):
        """One axis per keyword: two texts about the same thing have a cosine of 1."""
        self.embedded += len(texts)
        out = []
        for t in texts:
            v = [float(w in t.lower()) + 0.01 for w in WORDS]
            norm = sum(x * x for x in v) ** 0.5
            out.append(array("f", (x / norm for x in v)))
        return out

    def source(self, owner, extra):
        return list(self.tickets)

    def numbers(self):
        return [r[0] for r in self.db.execute("select number from issues")]


class Update(Base):
    def test_incremental_by_updated_at(self):
        self.tickets = [ticket("o/a", 1, "Broken button"), ticket("o/a", 2, "Audio latency")]
        self.assertEqual(similar.update(False, self.db, self.source)[0], 2)
        self.assertEqual(self.embedded, 2)
        self.assertEqual(similar.update(False, self.db, self.source)[0], 0)      # nothing changed
        self.tickets[0] = ticket("o/a", 1, "Broken button", updated="2026-12-02T10:00:00Z")   # same text
        self.assertEqual(similar.update(False, self.db, self.source)[0], 1)
        self.assertEqual(self.embedded, 2)                                        # the vector is reused
        self.tickets[0] = ticket("o/a", 1, "Broken mail button", updated="2026-12-03T10:00:00Z")
        similar.update(False, self.db, self.source)
        self.assertEqual(self.embedded, 3)

    def test_old_closed_issue_ignored(self):
        old = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        recent = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        self.tickets = [ticket("o/a", 1, "Old", state="closed", closed=old),
                        ticket("o/a", 2, "Recent", state="closed", closed=recent)]
        similar.update(True, self.db, self.source)
        self.assertEqual(self.numbers(), [2])

    def test_vanished_open_issue_removed_on_full_update(self):
        self.tickets = [ticket("o/a", 1, "A"), ticket("o/a", 2, "B")]
        similar.update(True, self.db, self.source)
        self.tickets = [ticket("o/a", 2, "B")]
        similar.update(True, self.db, self.source)
        self.assertEqual(self.numbers(), [2])

    def test_endpoint_down_keeps_the_index(self):
        self.tickets = [ticket("o/a", 1, "Button")]
        similar.update(True, self.db, self.source)
        self.patch_embed(down)
        self.tickets = [ticket("o/a", 1, "Button", updated="2026-12-09T00:00:00Z"), ticket("o/a", 3, "New mail")]
        with self.assertRaises(similar.Unavailable):
            similar.update(False, self.db, self.source)
        self.assertEqual(self.numbers(), [1])
        self.db.execute("update meta set v='2000-01-01T00:00:00+00:00'")
        with mock.patch.object(similar, "gh_search", self.source):
            self.assertIn("index not updated", similar.refresh(self.db))


class Closest(Base):
    def setUp(self):
        super().setUp()
        self.tickets = [ticket("o/a", 1, "Broken button"), ticket("o/a", 2, "Button does nothing"),
                        ticket("o/b", 3, "Chart button", state="closed",
                               closed=datetime.now(timezone.utc).isoformat()),
                        ticket("o/a", 4, "Invoice sent twice")]
        similar.update(True, self.db, self.source)

    def test_order_and_exclusion(self):
        (vec,) = self.fake_embed(["Broken button"])
        found = similar.closest(vec, self.db, 3, exclude=("o/a", 1))
        self.assertNotIn(1, [x[2] for x in found])
        self.assertTrue(found[0][0] >= found[1][0] >= found[2][0])
        self.assertEqual(sorted(x[2] for x in found[:2]), [2, 3])

    def test_repository_filter(self):
        (vec,) = self.fake_embed(["Button"])
        self.assertEqual({x[1] for x in similar.closest(vec, self.db, 5, repo="O/B")}, {"o/b"})

    def test_dossier_section(self):
        section = similar.dossier_section("o/a", 1, "Broken button", "")
        self.assertIn("#2", section)
        self.assertIn("other repository: o/b", section)
        self.assertNotIn("#1 ", section)

    def test_dossier_section_empty_when_endpoint_down(self):
        self.patch_embed(down)
        self.assertEqual(similar.dossier_section("o/a", 1, "Broken button", ""), "")


class Command(Base):
    def run_command(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = similar.main(["--no-update", *args])
        return code, out.getvalue()

    def test_probable_duplicate_in_the_targeted_repository_only(self):
        self.tickets = [ticket("o/a", 1, "Broken button"), ticket("o/b", 2, "Broken button")]
        similar.update(True, self.db, self.source)
        code, out = self.run_command("Broken button", "x", "--repo", "o/a")
        self.assertEqual(code, 0)
        self.assertIn("PROBABLE DUPLICATE", out)
        self.assertNotIn("o/b#2", out)
        _, out = self.run_command("Broken button", "x")
        self.assertEqual(out.count("PROBABLE DUPLICATE"), 2)

    def test_no_index_exit_2(self):
        self.assertEqual(self.run_command("Button")[0], 2)

    def test_endpoint_down_exit_2(self):
        self.tickets = [ticket("o/a", 1, "Broken button")]
        similar.update(True, self.db, self.source)
        self.patch_embed(down)
        self.assertEqual(self.run_command("Button")[0], 2)


class Text(unittest.TestCase):
    def test_template_removed_and_truncated(self):
        text = similar.issue_text("Title", "## Context\nA bug.\n\n## Criteria\n- [ ] fix it\n```\ncode\n```\n" + "x" * 5000)
        self.assertTrue(text.startswith("Title. A bug. fix it"))
        self.assertNotIn("Context", text)
        self.assertLessEqual(len(text), similar.MAX_BODY + 10)


if __name__ == "__main__":
    unittest.main()
