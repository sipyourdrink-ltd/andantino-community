"""Per-page OCR provenance through chunking, re-indexing, FTS and MCP."""

from contextlib import redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import andantino_bridge as bridge
    import kb_common as K
    import kb_index as index
    import kb_query as query


class OCRIndexTests(unittest.TestCase):
    def test_pages_do_not_merge_and_keep_source_lines(self):
        chunks = list(index._chunks("one\ntwo\f\fscan\fend", "example", {"ocr_pages": [3]}))
        self.assertEqual([c.idx for c in chunks], [0, 1, 2])
        self.assertEqual([c.start_line for c in chunks], [1, 4, 5])
        self.assertEqual([c.meta["ocr_page"] for c in chunks], [None, 3, None])
        self.assertEqual([c.text.split("\n\n")[-1] for c in chunks], ["one\ntwo", "scan", "end"])
        self.assertEqual(list(index._chunks("one\ftwo", "native", {})),
                         K.chunk_markdown("one\ftwo", title="native"))

    def test_query_and_bridge_preserve_only_real_ocr_locations(self):
        raw = [{"path": "a.pdf", "text": "text", "ocr_page": page} for page in (None, 2, 0)]
        hits = query._rows(raw, ["ocr_page"])
        tool = bridge.IndexTools.__new__(bridge.IndexTools)
        tool.engine = query
        tool.table = object()
        payload = {"hits": hits, "confidence": None, "verdict": None}
        with patch.object(tool, "approved_filter", return_value="fake"), \
             patch.object(query, "query_payload", return_value=payload), \
             patch.object(query, "_FTS_WARNED", []):
            results = tool.search("text")["hits"]
        for rows in (hits, results):
            self.assertNotIn("ocr_page", rows[0])
            self.assertEqual(rows[1]["ocr_page"], 2)
            self.assertNotIn("ocr_page", rows[2])

    @unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
    def test_old_schema_upgrade_relabel_and_revision(self):
        import lancedb

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = lancedb.connect(str(root / "lance"))
            schema = index._table(db, 2).schema
            for field in ("ocr_page", "ocr_revision"):
                schema = schema.remove(schema.get_field_index(field))
            db.drop_table(K.TABLE)
            old = db.create_table(K.TABLE, schema=schema)
            self.assertNotIn("ocr_page", query._cols(old))
            path = str(root / "example.pdf")
            record = dict.fromkeys(schema.names, "")
            record.update(path=path, file_sha256="a"*64, mtime=1.0, text="native",
                          chunk_idx=0, start_line=1, vector=[0.0, 1.0])
            old.add([record])
            self.assertEqual(index.load_have(old)[0][path], "a"*64)
            manifest = root / "manifest.jsonl"
            cache = root / "cache.txt"
            cache.write_text("native passage\forchard nectarines")
            row = dict(path=path, sha256="a"*64, cache=str(cache), kind="pdf",
                       mtime=1.0, ocr_pages=[2], ocr_revision="b"*64)
            calls = []

            def encode(texts):
                calls.extend(texts)
                return [[0.0, 1.0] for _ in texts]

            emb = SimpleNamespace(backend="test", name="test", dim=2, encode=encode, failed=0)
            with patch.multiple(K, LANCE_DIR=root/"lance", EMBEDDER_STAMP=root/"model.json",
                                Embedder=lambda *args: emb), \
                 patch.object(index, "index_substitution", return_value=None), \
                 patch.object(sys, "argv", ["kb_index.py", "--manifest", str(manifest), "--relabel"]), \
                 redirect_stdout(StringIO()):
                K.stamp_embedder(emb)
                for revision, expected in [("b", 2), ("b", 0), ("c", 2)]:
                    calls.clear()
                    row["ocr_revision"] = revision * 64
                    manifest.write_text(json.dumps(row) + "\n")
                    self.assertEqual(index.main(), 0)
                    self.assertEqual(len(calls), expected)
                    table = db.open_table(K.TABLE)
                    stored = sorted(table.to_arrow().to_pylist(), key=lambda r: r["chunk_idx"])
                    self.assertEqual([r["ocr_page"] for r in stored], [None, 2])
                    self.assertEqual({r["file_sha256"] for r in stored}, {"a"*64})
                    self.assertEqual({r["ocr_revision"] for r in stored}, {revision*64})
                    result = query.search(table, "orchard", mode="fts", rerank=False, xlang=False)
                    self.assertEqual(result[0]["ocr_page"], 2)
                    self.assertNotIn("native passage", result[0]["text"])
