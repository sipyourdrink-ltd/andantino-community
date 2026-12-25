"""Prepare synthetic approved passages without a model or a writable source index."""

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import lancedb

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import andantino_hybrid
    import kb_attach_vectors
    import kb_ingest_fts as ingest
    import kb_prepare_fts as prep
    import kb_query
    import kb_readiness
    from kb_vector_journal import VectorJournal


def metadata(path, title="Orchard Almanac", *, preamble=""):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:'
                      'xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/>'
                      '</rootfiles></container>')
        book.writestr("OEBPS/content.opf", preamble + '<package xmlns="http://www.idpf.org/2007/opf">'
                      '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                      f'<dc:title>{title}</dc:title></metadata></package>')


CODE = '```html\n<div class="example">\ninside\n</div>\n```'
TABLE = '| Name | Quantity |\n| ---- | -------- |\n| Pear | 12 |'
BODY = ('# Spring\n\n## Seedlings\n\n<div id="ch001.xhtml#s1" class="section level2">\n\n'
        '<div class="epub-source">\n\nPurple quince.\n\n</div>\n\n'
        + CODE + '\n\n' + TABLE + '\n\n</div>')


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.library = self.root / "books"
        self.library.mkdir()
        self.book = self.library / "book.epub"
        self.index = self.root / "raw"
        self.out = self.root / "prepared"
        metadata(self.book)

    def ingest(self, body=BODY):
        note = self.library / "note.md"
        note.write_text('<div class="note">\nKeep markup in original Markdown.\n</div>')
        original = ingest.extract

        def extract(path, common):
            return (body, None) if path == self.book else original(path, common)

        with patch.object(ingest, "extract", side_effect=extract):
            ingest.ingest(self.index, self.library, None)

    def table(self, base):
        return lancedb.connect(str(base / "lance")).open_table("chunks")

    def test_cli_preserves_raw_rows_citations_scope_and_searchable_heading(self):
        self.ingest()
        original = self.table(self.index).to_arrow().to_pylist()
        output = subprocess.run([sys.executable, "-IB", ENGINE / "kb_prepare_fts.py",
                                 "--index", self.index, "--destination", self.out],
                                check=True, text=True, capture_output=True, timeout=60)
        summary = json.loads(output.stdout)
        self.assertEqual(summary["changed_chunks"], 1)
        self.assertEqual(summary["div_lines_removed"], 4)
        self.assertEqual(summary["retitled_chunks"], 1)
        self.assertEqual(summary["chunks"], 2)
        stamp = (self.out / "preparation.json").read_text()
        self.assertEqual(json.loads(stamp)["version"], 1)
        for private in ("Orchard", "book.epub", str(self.root)):
            self.assertNotIn(private, output.stdout + output.stderr + stamp)
        self.assertEqual(kb_readiness.load(self.index), kb_readiness.load(self.out))
        self.assertEqual((self.index / "fts-ingest-report.jsonl").read_bytes(),
                         (self.out / "fts-ingest-report.jsonl").read_bytes())
        self.assertEqual(self.table(self.index).to_arrow().to_pylist(), original)
        table = self.table(self.out)
        rows = table.to_arrow().to_pylist()
        self.assertEqual(rows[0]["heading_path"], "Orchard Almanac > Spring > Seedlings")
        self.assertIn(CODE, rows[0]["text"])
        self.assertIn(TABLE, rows[0]["text"])
        self.assertNotIn("epub-source", rows[0]["text"])
        self.assertEqual(rows[1]["text"], original[1]["text"])
        for row, raw in zip(rows, original, strict=True):
            for key, value in raw.items():
                self.assertEqual(row["source_" + key if key in ("text", "heading_path") else key], value)
        self.assertTrue(kb_query.search(table, "Almanac", mode="fts"))
        model = andantino_hybrid.contract("a" * 64, "1.2.3")
        with VectorJournal(self.out, self.root / "vectors.sqlite3", model) as journal:
            self.assertEqual([r["text"] for r in journal.pending_batch(2)], [r["text"] for r in rows])
            self.assertIn("preparation.json", journal.source.provenance["scan_metadata"])
        with self.assertRaisesRegex(ValueError, "unprepared"):
            prep.prepare(self.out, self.root / "again")

    def test_uncertain_split_fences_and_wrapper_only_rows_are_retained(self):
        body = '# Example\n\n```html\n' + '<div class="code">\n' * 490 + '```\n\n# End\n\n</div>'
        self.ingest(body)
        raw = self.table(self.index).to_arrow().to_pylist()
        summary = prep.prepare(self.index, self.out)
        self.assertGreater(summary["uncertain_chunks"], 3)
        self.assertEqual(summary["changed_chunks"], 0)
        prepared = self.table(self.out).to_arrow().to_pylist()
        self.assertEqual([r["text"] for r in raw], [r["text"] for r in prepared])
        row = {"path": str(self.book), "heading_path": "Unknown", "text": "Different prefix"}
        stats = Counter()
        prep.prepare_row(row, {str(self.book): "Orchard"}, set(), stats)
        self.assertEqual(stats["uncertain_chunks"], 1)
        self.assertEqual(row["text"], row["source_text"])

    def test_title_limits_and_structural_cleanup(self):
        for title in ("book", "ISBN 978-000-000-000-0", "a" * 241, "a" * (2 * 1024 * 1024)):
            metadata(self.book, title)
            self.assertIsNone(prep.epub_title(self.book))
        metadata(self.book, preamble="<!DOCTYPE package>")
        self.assertIsNone(prep.epub_title(self.book))
        metadata(self.book, "  היסטוריה  &amp;   Сад ")
        self.assertEqual(prep.epub_title(self.book), "היסטוריה & Сад")
        self.book.write_bytes(b"bad archive")
        self.assertIsNone(prep.epub_title(self.book))
        unchanged = ('Inline <div class="x">note</div>\n    <div class="code">\n'
                     '~~~html\n<div id="inside">\n</div>\n~~~')
        self.assertEqual(prep.clean_body(unchanged), (unchanged, 0))
        self.assertIsNone(prep.clean_body('<div style="align:center">\nExample\n</div>'))
        self.assertIsNone(prep.clean_body('````text\n<div id="inside">\n```'))

    def test_ambiguous_titles_and_authored_markup_preserve_input(self):
        metadata(self.book, "First title</dc:title><dc:title>Second title")
        self.assertIsNone(prep.epub_title(self.book))
        self.ingest("# Leaf\n\nA simple passage.")
        result = prep.prepare(self.index, self.out)
        self.assertEqual(result["epubs_without_title"], 1)
        self.assertEqual(result["changed_chunks"], 0)

        for body in (
            '<div class="authored">\nProse\n</div>',
            '<div id="custom-id">\nProse\n</div>',
            '<div class="section chapter">\nNo closing tag',
            'No opener\n</div>',
            '</div>\nProse\n<div class="epub-source">',
            '<div class="epub-source">\n<div class="nested">\nProse\n</div>\n</div>',
        ):
            with self.subTest(body=body):
                row = {"path": str(self.book), "heading_path": "book", "text": "book\n\n" + body}
                stats = Counter()
                prep.prepare_row(row, {str(self.book): "New title"}, set(), stats)
                self.assertEqual(row["text"], row["source_text"])
                self.assertEqual(row["heading_path"], row["source_heading_path"])
                self.assertEqual(stats["uncertain_chunks"], 1)
        for name in ("book-sections-row-content", "epub-source", "section chapter",
                     "section level1", "section level2 heading-2"):
            body = f'<div class="{name}">\nContent\n</div>'
            self.assertEqual(prep.clean_body(body), ("Content", 2))

    def test_incremental_publication_seeds_only_identical_prepared_inputs(self):
        self.ingest()
        prep.prepare(self.index, self.out)
        model = andantino_hybrid.contract("a" * 64, "1.2.3")
        vector = [1.0] + [0.0] * 1023
        cache = self.root / "first.db"
        with VectorJournal(self.out, cache, model) as journal:
            rows = journal.pending_batch(10)
            journal.commit_batch([r["id"] for r in rows], [{"id": r["id"], "vector": vector} for r in rows])

        # Same body, different metadata. Only the revised title needs a new vector.
        metadata(self.book, "Autumn Almanac")
        self.ingest()
        second = self.root / "second"
        next_cache = self.root / "second.db"
        prep.prepare(self.index, second)
        with VectorJournal(second, next_cache, model) as journal:
            self.assertEqual(journal.seed_completed(cache), 1)
            [pending] = journal.pending_batch(10)
            self.assertTrue(pending["text"].startswith("Autumn Almanac > Spring > Seedlings"))
            journal.commit_batch([pending["id"]], [{"id": pending["id"], "vector": vector}])
        candidate = self.root / "hybrid"
        kb_attach_vectors.attach_vectors(second, next_cache, candidate, model)
        self.assertEqual((candidate / prep.STAMP).read_bytes(), (second / prep.STAMP).read_bytes())
        [hit] = [row for row in self.table(candidate).to_arrow().to_pylist() if row["path"] == str(self.book)]
        self.assertEqual(hit["text"], pending["text"])
        self.assertIn("epub-source", hit["source_text"])
        self.assertEqual(hit["source_heading_path"], "book > Spring > Seedlings")

    def test_changed_book_or_scan_blocks_publication(self):
        self.ingest()
        with self.assertRaisesRegex(ValueError, "separate"):
            prep.prepare(self.index, self.library / "nested")
        original = self.book.read_bytes()
        metadata(self.book, "Different")
        with self.assertRaisesRegex(ValueError, "changed"):
            prep.prepare(self.index, self.out)
        self.assertFalse(self.out.exists())
        self.book.write_bytes(original)
        publish = prep.publish_metadata

        def invalidate(*args):
            publish(*args)
            (self.index / "library-readiness.json").unlink()

        with patch.object(prep, "publish_metadata", side_effect=invalidate):
            with self.assertRaisesRegex(ValueError, "source index or approved scan changed"):
                prep.prepare(self.index, self.out)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
