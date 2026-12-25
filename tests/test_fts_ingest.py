"""Exercise Linux ingestion and approved, CPU-only search with synthetic sources."""

from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile


ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import andantino_bridge as bridge
    import kb_common as common
    import kb_ingest_fts as ingest
    import kb_query as query
    import kb_readiness as readiness


def fictional_epub(path):
    container = """<?xml version="1.0"?>
    <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
      <rootfiles><rootfile full-path="OEBPS/book.opf"
         media-type="application/oebps-package+xml"/></rootfiles>
    </container>"""
    package = """<?xml version="1.0"?>
    <package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
        <dc:identifier id="id">urn:example:fictional-book</dc:identifier>
        <dc:title>Orchard Atlas</dc:title><dc:language>en</dc:language>
      </metadata>
      <manifest>
        <item id="part1" href="first.xhtml" media-type="application/xhtml+xml"/>
        <item id="part2" href="last.xhtml" media-type="application/xhtml+xml"/>
      </manifest>
      <spine><itemref idref="part1"/><itemref idref="part2"/></spine>
    </package>"""
    parts = {
        "first.xhtml": "<h1>The First Orchard</h1><p>Seedlings marked the lookout.</p>",
        "last.xhtml": "<h1>The Last Orchard</h1><h2>Night watch</h2><p>Quincewood burns blue.</p>",
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        book.writestr("META-INF/container.xml", container)
        book.writestr("OEBPS/book.opf", package)
        for name, content in parts.items():
            book.writestr("OEBPS/" + name,
                          '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Orchard</title>'
                          f"</head><body>{content}</body></html>")


class FTSIngestTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.index = root / "index"
        self.source = root / "books"
        self.source.mkdir()
        self.selection = root / "selection.json"
        self.enterContext(patch.object(common, "LANCE_DIR", self.index / "lance"))
        self.enterContext(patch.object(common, "Embedder", side_effect=AssertionError("model loaded")))
        self.enterContext(patch.object(query, "reranker", side_effect=AssertionError("reranker loaded")))
        self.enterContext(patch.object(query, "_FTS_WARNED", []))

    def write(self, name, text):
        path = self.source / name
        path.write_text(text, encoding="utf-8")
        return path

    def select(self, *names):
        self.selection.write_text(json.dumps(names), encoding="utf-8")
        return self.selection

    def snapshot(self):
        snapshot = readiness.load(self.index)
        self.assertIsNotNone(snapshot)
        self.assertIsNotNone(snapshot.where)
        return snapshot

    def test_cli_indexes_last_epub_chapter_and_hides_unselected_files(self):
        book = self.source / "atlas.epub"
        fictional_epub(book)
        self.write("omitted.txt", "Quincewood grows behind an unrelated warehouse.")
        self.write("malformed.epub", "This file has no readable archive.")
        selection = self.select("atlas.epub", "malformed.epub")
        result = subprocess.run([sys.executable, "-IB", str(ENGINE / "kb_ingest_fts.py"),
                                 "--root", str(self.source), "--index", str(self.index),
                                 "--paths-file", str(selection)], check=True,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(result.stdout)["ready"], 1)
        table = query.open_table()
        self.assertEqual(table.count_rows(), 2)
        self.assertNotIn("vector", table.schema.names)
        self.assertNotIn("depth", table.schema.names)
        with self.assertRaisesRegex(ValueError, "no embeddings"):
            query.search(table, "Quincewood", mode="vector")
        hits = query.search(table, "Quincewood", mode="fts", where=self.snapshot().where)
        self.assertEqual([hit["path"] for hit in hits], [str(book)])
        self.assertTrue(hits[0]["heading_path"].endswith("The Last Orchard > Night watch"))
        self.assertIn("Quincewood burns blue.", hits[0]["text"])
        report = (self.index / "fts-ingest-report.jsonl").read_text()
        self.assertIn('"reason": "unreadable"', report)
        self.assertNotIn("omitted", report)
        self.assertNotIn("malformed", result.stdout + result.stderr)

    def test_incomplete_run_is_unavailable_and_resumes_without_reprocessing(self):
        first = self.write("first.txt", "The Nectarine orchard opens at sunrise.")
        second = self.write("second.md", "# Final chapter\n\nQuincewood is ready.")
        original = ingest.rows_for_book

        self.assertEqual(ingest.ingest(self.index, self.source, self.select("first.txt"))["ready"], 1)
        bridge_tools = bridge.IndexTools(self.index)
        self.assertEqual(bridge_tools.status()["chunks"], 1)
        published_manifest = (self.index / "harvest/manifest.jsonl").read_bytes()
        first.write_text("Nectarine orchard opens at dusk.", encoding="utf-8")

        def interrupt(path, *args):
            if path == second:
                raise RuntimeError("interrupted")
            return original(path, *args)

        with patch.object(ingest, "rows_for_book", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                ingest.ingest(self.index, self.source, None)
        self.assertIsNone(readiness.load(self.index))
        with self.assertRaisesRegex(ValueError, "Approved library changed"):
            bridge_tools.status()
        self.assertEqual((self.index / "harvest/manifest.jsonl").read_bytes(), published_manifest)

        with patch.object(ingest, "rows_for_book", wraps=original) as build:
            summary = ingest.ingest(self.index, self.source, None)
        self.assertEqual((summary["ready"], summary["resumed"]), (2, 1))
        self.assertEqual([call.args[0] for call in build.call_args_list], [second])
        self.assertEqual(query.open_table().count_rows(), 2)
        self.assertFalse(query.search(query.open_table(), "sunrise", mode="fts", where=self.snapshot().where))

    def test_source_change_cannot_checkpoint_text_under_an_old_digest(self):
        book = self.write("orchard.md", "# Orchard\n\nNectarines ripen in summer.")
        original = ingest.rows_for_book
        original_text = book.read_text()

        def changing_source(path, *args):
            path.write_text("# Orchard\n\nTemporary wording during an edit.")
            try:
                return original(path, *args)
            finally:
                path.write_text(original_text)

        with patch.object(ingest, "rows_for_book", side_effect=changing_source):
            with self.assertRaisesRegex(ValueError, "source changed"):
                ingest.ingest(self.index, self.source, None)
        self.assertIsNone(readiness.load(self.index))
        summary = ingest.ingest(self.index, self.source, None)
        self.assertEqual((summary["ready"], summary["resumed"]), (1, 0))
        table = query.open_table()
        self.assertTrue(query.search(table, "Nectarines", mode="fts", where=self.snapshot().where))
        self.assertFalse(query.search(table, "Temporary", mode="fts", where=self.snapshot().where))

    def test_narrowing_selection_removes_old_rows_and_rejects_paths_outside(self):
        self.write("first.txt", "The Nectarine orchard opens at sunrise.")
        second = self.write("second.txt", "The Nectarine orchard opens at dusk.")
        self.assertEqual(ingest.ingest(self.index, self.source, None)["ready"], 2)
        summary = ingest.ingest(self.index, self.source, self.select(second.name))
        self.assertEqual((summary["ready"], summary["resumed"]), (1, 1))
        table = query.open_table()
        self.assertEqual(table.count_rows(), 1)
        self.assertEqual(query.search(table, "Nectarine", mode="fts", where=self.snapshot().where)[0]["path"],
                         str(second))
        with self.assertRaisesRegex(ValueError, "below the approved folder"):
            ingest.ingest(self.index, self.source, self.select("../outside.txt"))
        self.assertEqual(self.snapshot().payload["ready"], 1)

    def test_truncated_book_is_reported(self):
        self.write("atlas.md", "# First\n\nFirst part.\n\n# Second\n\nSecond part.")
        with patch.object(common, "MAX_BOOK_CHUNKS", 1):
            summary = ingest.ingest(self.index, self.source, None)
        self.assertEqual((summary["chunks"], summary["truncated"]), (1, 1))
        report = json.loads((self.index / "fts-ingest-report.jsonl").read_text())
        self.assertEqual(report["reason"], "chunk-limit")


if __name__ == "__main__":
    unittest.main()
