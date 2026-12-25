"""Rescanning one folder must preserve retained rows and scope search to the latest scan."""

from contextlib import redirect_stdout
import importlib.util
from io import StringIO
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_common as K
    import kb_harvest as harvest
    import kb_index as index
    import kb_query as query
    import kb_readiness as readiness
    import kb_serve as serve


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
class LibraryIndexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.kb = self.root / "kb"
        emb = SimpleNamespace(backend="test", name="test", dim=2, failed=0,
                              encode=lambda texts: [[1.0, 0.0] for _ in texts])
        self.enterContext(patch.multiple(K, LANCE_DIR=self.kb / "lance",
                                         EMBEDDER_STAMP=self.kb / "model.json",
                                         Embedder=lambda *args: emb))
        self.enterContext(patch.object(index, "index_substitution", return_value=None))
        self.enterContext(patch.object(harvest, "CACHE", self.kb / "harvest/text"))

    def scan(self, folder):
        previous = readiness.load(self.kb)
        work = self.kb / "harvest"
        candidates, manifest = work / "candidates.jsonl", work / "manifest.jsonl"
        harvest.phase_walk([folder], work, candidates, work / "skipped.jsonl")
        harvest.phase_extract(1, candidates, manifest)
        harvest.phase_dedup([manifest], manifest)
        harvest.phase_classify(time.time(), manifest)
        harvest.phase_order(manifest, work / "manifest.ordered.jsonl")
        command = serve.index_commands(folder, self.kb)[-1]
        with patch.object(sys, "argv", command[1:]), redirect_stdout(StringIO()):
            self.assertEqual(index.main(), 0)

        files = readiness.observed_files(self.kb, folder)
        _, approved = serve.document_readiness(self.kb, files)
        readiness.save(self.kb, readiness.complete(folder, files, approved, previous))
        return serve.IndexJob(self.kb)

    def labels(self, path):
        rows = query.open_table().to_arrow().to_pylist()
        return [{key: row[key] for key in index.META_FIELDS} for row in rows if row["path"] == str(path)]

    def test_scanning_another_folder_only_backfills_missing_labels(self):
        first, second = self.root / "North", self.root / "South"
        first.mkdir()
        second.mkdir()
        source = first / "orchard.txt"
        source.write_text("Orchard sunrise in the northern valley.")
        other = second / "orchard.txt"
        other.write_text("Orchard harvest in the southern valley.")
        self.scan(first)
        original = self.labels(source)
        self.assertTrue(original[0]["topic"])
        # Simulate a retained index that predates one of the metadata columns.
        self.assertEqual(original[0]["file_kind"], "txt")
        query.open_table().drop_columns(["file_kind"])

        job = self.scan(second)
        self.assertIsNone(job.search_filter(str(first)))
        where = job.search_filter(str(second))
        self.assertTrue(where)
        hits = query.search(query.open_table(), "orchard", mode="fts", where=where,
                            rerank=False, xlang=False)
        self.assertEqual([hit["path"] for hit in hits], [str(other)])
        self.assertEqual(self.labels(source), original)

    def test_rescan_excludes_removed_file_without_relabeling_it(self):
        folder = self.root / "Orchard"
        folder.mkdir()
        apple, plum = folder / "apple.txt", folder / "plum.txt"
        apple.write_text("The orchard has many apple trees.")
        plum.write_text("The orchard has many plum trees.")
        self.scan(folder)
        original = self.labels(plum)
        self.assertTrue(original[0]["topic"])

        plum.unlink()
        job = self.scan(folder)
        report = job.readiness(str(folder))
        self.assertEqual((report["ready"], report["total"], report["removed"]), (1, 1, 1))
        where = job.search_filter(str(folder))
        self.assertTrue(where)
        counts = query.grounding(query.open_table(), "apple plum", where=where)
        self.assertEqual(dict(counts), {"apple": 1, "plum": 0})
        self.assertEqual(self.labels(plum), original)

    def test_rescan_removes_rows_of_a_link_that_leaves_the_folder(self):
        folder = self.root / "Orchard"
        folder.mkdir()
        kept, moved = folder / "apple.txt", folder / "plum.txt"
        kept.write_text("The orchard has many apple trees.")
        moved.write_text("The orchard has many plum trees.")
        self.scan(folder)
        self.assertTrue(self.labels(moved))

        # The indexed name now stands for a file elsewhere.
        outside = self.root / "plum.txt"
        moved.rename(outside)
        moved.symlink_to(outside)
        self.scan(folder)
        self.assertEqual(self.labels(moved), [])
        self.assertTrue(self.labels(kept))

    def test_a_number_in_a_name_does_not_count_for_its_words(self):
        folder, other = self.root / "Papers", self.root / "Other"
        folder.mkdir()
        other.mkdir()
        (folder / "a.txt").write_text("Annual report and the key to chapter Ⅳ of 2024. Draft 1.")
        (folder / "b.txt").write_text("Кодекс РФ, 2025.")
        (other / "c.txt").write_text("The word кузщке is in another folder.")
        self.scan(other)
        where = self.scan(folder).search_filter(str(folder))
        found = {
            "report_2024": 1, "кузщке_2024": 0, "2024_кузщке": 0, "кузщке_2024_2025": 0,  # the year is in a document
            "акт_рф": 1, "акт_рф_2025": 1,  # a part of two letters counts
            "кузщке2024": 0, "chapter_ⅳ": 1, "срфзеук_ⅳ": 0,
        }
        for query_text, words in [
            *((name, {name: count}) for name, count in found.items()),
            ("chapter_Ⅳ", {"chapter_ⅳ": 1}),
            ("report_2022 report_2023 2024", {"report_2022": 1, "report_2023": 1}),
            ("2024 2024_2025 ____", {}),
            # A combining mark ends a word, and one can come from the lower case of a letter.
            ("key_1\ufe0f\u20e3_draft", {"key_1": 1, "_draft": 1}),
            ("АФИ\u03062024_кузщке", {"афи": 0, "2024_кузщке": 0}),
            ("\u01302024_кузщке", {"2024_кузщке": 0}),
        ]:
            with self.subTest(query_text):
                self.assertEqual(serve.term_counts(query_text, where=where)["words"], words)
        self.assertEqual(serve.term_counts("кузщке_2024 2024", where=where)["grounding"],
                         {"кузщке_2024": 1, "2024": 1})
