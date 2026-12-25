"""A source-focused follow-up must recover passages without expanding scope."""

import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import kb_passages


class SourceFilterTests(unittest.TestCase):
    def test_narrows_an_approved_scope_with_a_literal_relative_path(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE chunks(path TEXT, approved INTEGER, chunk_idx INTEGER)")
            db.executemany("INSERT INTO chunks VALUES (?, ?, ?)", [
                ("/books/Notes/Jane's guide.epub", 1, 0),
                ("/books/Notes/Jane's guide.epub", 0, 1),
                ("/books/another.epub", 1, 0),
            ])
            where = kb_passages.source_filter(Path("/books"), "approved = 1", "Notes/Jane's guide.epub")
            self.assertEqual(db.execute("SELECT chunk_idx FROM chunks WHERE " + where).fetchall(), [(0,)])

    def test_approval_is_required_and_source_cannot_change_the_library(self):
        for library, where in [(None, "approved = 1"), (Path("/books"), None),
                               (Path("/books"), ""), (Path("books"), "approved = 1")]:
            with self.subTest(library=library, where=where), self.assertRaises(ValueError):
                kb_passages.source_filter(library, where, "guide.epub")
        for source in (None, 1, "", " ", ".", "..", "../guide.epub", "a/../guide.epub",
                       "/books/guide.epub", "a//guide.epub", "./guide.epub", "a/./guide.epub",
                       "a\\guide.epub", "guide.epub/", "guide\x00.epub", "guide\n.epub", "a" * 1025):
            with self.subTest(source=source), self.assertRaises(ValueError):
                kb_passages.source_filter(Path("/books"), "approved = 1", source)

    def test_preserves_unicode_spaces_and_does_not_touch_original_files(self):
        with patch.object(Path, "open", side_effect=AssertionError("must not open a book")), \
             patch.object(Path, "resolve", side_effect=AssertionError("must not resolve source paths")):
            where = kb_passages.source_filter(Path("/books"), "approved = 1", "Проект/הערות 1.epub")
        self.assertEqual(where, "(approved = 1) AND path = '/books/Проект/הערות 1.epub'")


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the Linux engine's LanceDB")
class PassageFollowupTests(unittest.TestCase):
    def test_explicit_passages_do_not_drop_other_full_book_additions(self):
        import lancedb
        from lancedb.index import FTS
        with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
            import kb_common as common
            import kb_query as query

        with tempfile.TemporaryDirectory() as root:
            db = lancedb.connect(str(Path(root) / "lance"))
            rows = [{"path": "/books/guide.epub", "heading_path": "Orchard",
                     "chunk_idx": i, "start_line": i + 1, "text": "lantern " + text,
                     "mtime": 1.0, "root": "books", "depth": None if i == 0 else "extra"}
                    for i, text in enumerate(("overview", "oil level is seven", "glass cleaning"))]
            table = db.create_table("chunks", rows)
            table.create_index("text", config=FTS(**common.fts_index_kwargs()))
            where = kb_passages.source_filter(Path("/books"), "true", "guide.epub")
            for options in ({"per_chunk": True}, {"collapse": "none"}):
                with self.subTest(options=options), patch.object(query, "_FTS_WARNED", []):
                    hits = query.search(table, "lantern", k=5, mode="fts", where=where,
                                        rerank=False, xlang=False, **options)
                self.assertEqual({h["chunk_idx"] for h in hits}, {0, 1, 2})

    def test_followup_returns_other_passages_of_the_hit_without_unapproved_rows(self):
        import lancedb
        from lancedb.index import FTS
        with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
            import kb_common as common
            import kb_query as query

        with tempfile.TemporaryDirectory() as root:
            db = lancedb.connect(str(Path(root) / "lance"))
            rows = [
                {"path": path, "heading_path": heading, "chunk_idx": chunk,
                 "start_line": 1 + chunk * 10, "text": text, "mtime": 1.0,
                 "root": "books", "file_sha256": "a" * 64, "approved": approved}
                for path, heading, chunk, text, approved in [
                    ("/books/guide.epub", "Orchard overview", 0, "Orchard harvest threshold. Orchard harvest threshold.", True),
                    ("/books/guide.epub", "Orchard harvesting", 1, "The orchard harvest threshold is seven ripe fruit.", True),
                    ("/books/guide.epub", "Orchard storage", 2, "Orchard harvest storage uses a shaded shed.", True),
                    ("/books/guide.epub", "Unapproved row", 3, "Orchard harvest threshold. " * 20, False),
                    ("/books/unapproved.epub", "Unapproved source", 0, "Orchard harvest threshold. " * 20, False),
                    ("/books/another.epub", "Other orchard", 0, "Orchard harvest threshold.", True),
                ]
            ]
            table = db.create_table("chunks", rows)
            table.create_index("text", config=FTS(**common.fts_index_kwargs()))
            where = "approved = true"
            with patch.object(query, "_FTS_WARNED", []):
                defaults = query.search(table, "orchard harvest threshold", k=5, mode="fts",
                                        where=where, rerank=False, xlang=False)
                scoped = kb_passages.source_filter(Path("/books"), where, "guide.epub")
                followup = query.search(table, "orchard harvest threshold", k=5, mode="fts",
                                        where=scoped, per_chunk=True, rerank=False, xlang=False)
            self.assertEqual(len([h for h in defaults if h["path"] == "/books/guide.epub"]), 1)
            self.assertEqual({h["path"] for h in followup}, {"/books/guide.epub"})
            self.assertEqual({h["chunk_idx"] for h in followup}, {0, 1, 2})
            self.assertTrue(any("seven ripe fruit" in h["text"] for h in followup))
            self.assertEqual([h["rank"] for h in followup], [1, 2, 3])
            self.assertFalse(query._FTS_WARNED)


if __name__ == "__main__":
    unittest.main()
