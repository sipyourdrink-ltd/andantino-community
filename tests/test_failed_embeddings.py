"""A text without an embedding is an error or a retry, never a vector of zeros."""

from contextlib import redirect_stderr, redirect_stdout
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
    import kb_common as K
    import kb_harvest as harvest
    import kb_index as index
    import kb_query as query
    import kb_readiness as readiness
    import kb_serve as serve
    import kb_translate


class FakeRunner(K.Embedder):
    """The real embedder with the local runner's HTTP call replaced."""

    def __init__(self, *_args):
        self.backend, self.name, self.dim = "ollama", "test", 2
        self.ok = self.failed = self.down = 0
        self.bad, self.stopped = (), False
        self.asked = []

    def _ollama_batch(self, texts, timeout=600):
        self.asked.extend(texts)
        if self.stopped or any(word in text for text in texts for word in self.bad):
            raise OSError("runner stopped")
        return [[1.0, float(len(text))] for text in texts]


class EncodeTests(unittest.TestCase):
    def setUp(self):
        self.emb = FakeRunner()

    def test_a_failed_question_is_an_error(self):
        self.emb.bad = ("plum",)
        for _ in range(10):  # The same error every time, also in a long-lived server.
            with self.assertRaisesRegex(K.EmbeddingError, "runner stopped"):
                self.emb.encode(["plum"], kind="query")
        self.assertEqual(self.emb.encode(["apple"], kind="query"), [[1.0, 5.0]])

    def test_a_failed_passage_has_no_vector_and_the_rest_keep_theirs(self):
        self.emb.bad = ("plum",)
        self.assertEqual(self.emb.encode(["fig", "plum", "apple"]), [[1.0, 3.0], None, [1.0, 5.0]])
        self.assertEqual((self.emb.ok, self.emb.failed), (2, 1))

    def test_an_answer_with_too_few_vectors_is_a_failure(self):
        with patch.object(self.emb, "_ollama_batch", return_value=[]):
            self.assertEqual(self.emb.encode(["fig"]), [None])
            with self.assertRaises(K.EmbeddingError):
                self.emb.encode(["fig"], kind="query")

    def test_an_unusable_vector_is_a_failure(self):
        for vector in ([0.0, 0.0], [1.0], [1.0, float("nan")], [1.0, float("inf")]):
            with self.subTest(vector), patch.object(self.emb, "_ollama_batch", return_value=[vector]):
                self.assertEqual(self.emb.encode(["fig"]), [None])
                with self.assertRaises(K.EmbeddingError):
                    self.emb.encode(["fig"], kind="query")

    def test_rejected_passages_do_not_stop_the_build(self):
        self.emb.bad = ("plum",)
        self.assertEqual(self.emb.encode(["plum"] * 20 + ["fig"]), [None] * 20 + [[1.0, 3.0]])

    def test_a_runner_that_is_down_stops_the_build(self):
        self.emb.stopped = True
        self.assertEqual(self.emb.encode(["fig"] * 7), [None] * 7)
        with self.assertRaisesRegex(RuntimeError, "failing persistently"):
            self.emb.encode(["fig"])

    def test_a_short_outage_does_not_stop_the_build(self):
        self.emb.stopped = True
        self.emb.encode(["fig"] * 7)
        self.emb.stopped = False
        self.emb.encode(["fig"])
        self.emb.stopped = True
        self.assertEqual(self.emb.encode(["fig"] * 7), [None] * 7)


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
class IndexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.kb, self.folder = self.root / "kb", self.root / "Orchard"
        self.folder.mkdir()
        self.emb = FakeRunner()
        work = self.kb / "harvest"
        self.enterContext(patch.multiple(
            K, KB_ROOT=self.kb, LANCE_DIR=self.kb / "lance", EMBEDDER_STAMP=self.kb / "model.json",
            Embedder=lambda *args: self.emb))
        self.enterContext(patch.multiple(
            harvest, HARVEST=work, CANDIDATES=work / "candidates.jsonl",
            SKIPPED=work / "skipped.jsonl", MANIFEST=work / "manifest.jsonl", CACHE=work / "text"))
        self.enterContext(patch.object(index, "index_substitution", return_value=None))
        self.apple, self.plum = self.folder / "apple.txt", self.folder / "plum.txt"
        self.apple.write_text("The orchard has many apple trees.")
        # Several passages, one of which cannot be embedded.
        self.plum.write_text("\n\n".join(
            f"Paragraph {n} of the ledger. " + "The orchard has many plum trees. " * 30
            + ("The quincewood lantern stayed lit." if n == 5 else "")
            for n in range(10)))

    def scan(self, *options):
        """The commands the app runs, in this process. Returns the index summary."""
        previous = readiness.load(self.kb)
        out, self.err = StringIO(), StringIO()
        for command in serve.index_commands(self.folder, self.kb):
            module = harvest if command[1].endswith("kb_harvest.py") else index
            extra = options if module is index else ()
            args = module._parser().parse_args([*command[2:], *extra])
            with redirect_stdout(out), redirect_stderr(self.err):
                self.assertEqual(module.main(args), 0)
        files = readiness.observed_files(self.kb, self.folder)
        _, approved = serve.document_readiness(self.kb, files)
        self.report = readiness.complete(self.folder, files, approved, previous)
        readiness.save(self.kb, self.report)
        return json.loads(out.getvalue().splitlines()[-1])

    def rows(self, path):
        return [r for r in query.open_table().to_arrow().to_pylist() if r["path"] == str(path)]

    def test_a_file_with_a_failed_passage_is_not_stored_and_is_retried(self):
        self.emb.bad = ("quincewood",)
        summary = self.scan("--batch", "2")
        self.assertEqual(self.rows(self.plum), [])
        self.assertEqual(len(self.rows(self.apple)), 1)
        self.assertEqual((summary["embed_failures"], summary["files_not_embedded"]), (1, 1))
        self.assertEqual((summary["files_reembedded"], summary["chunks_added"]), (1, 1))
        self.assertIn("1 passage in 1 file has no embedding", self.err.getvalue())
        self.assertEqual((self.report.payload["ready"], self.report.payload["total"]), (1, 2))
        self.assertEqual(self.report.payload["skipped"], [{"reason": "not-indexed", "count": 1}])

        # The files did not change; only the one that failed is read again.
        self.emb.bad, self.emb.asked = (), []
        summary = self.scan()
        rows = self.rows(self.plum)
        self.assertGreater(len(rows), 2)
        self.assertEqual(len(self.emb.asked), len(rows))
        self.assertTrue(all(any(r["vector"]) for r in rows))
        self.assertEqual((summary["embed_failures"], summary["files_not_embedded"]), (0, 0))
        self.assertEqual(self.err.getvalue(), "")
        self.assertEqual(self.report.payload["ready"], 2)

    def test_a_first_scan_where_every_file_fails_leaves_an_empty_index(self):
        self.emb.bad = ("orchard",)
        self.plum.write_text("The orchard has many plum trees.")
        summary = self.scan()
        self.assertEqual((summary["chunks_total"], summary["files_not_embedded"]), (0, 2))
        self.assertIn("2 passages in 2 files have no embedding", self.err.getvalue())
        self.assertEqual(self.report.payload["ready"], 0)
        self.emb.bad = ()
        self.scan()
        self.assertEqual(self.report.payload["ready"], 2)

    def test_many_rejected_passages_do_not_block_later_runs(self):
        for n in range(10):
            (self.folder / f"bad{n}.txt").write_text(f"Note {n}: the medlar ledger.")
        self.emb.bad = ("medlar",)
        self.assertEqual(self.scan()["files_not_embedded"], 10)
        # Read after the ten files that fail again.
        late = self.folder / "zinnia.txt"
        late.write_text("The zinnia bed is by the south wall.")
        summary = self.scan()
        self.assertEqual((summary["files_not_embedded"], summary["chunks_added"]), (10, 1))
        self.assertEqual(len(self.rows(late)), 1)
        self.assertEqual((self.report.payload["ready"], self.report.payload["total"]), (3, 13))

    def test_parallel_batches_keep_the_same_rule(self):
        self.emb.bad = ("quincewood",)
        summary = self.scan("--batch", "2", "--workers", "3")
        self.assertEqual(self.rows(self.plum), [])
        self.assertEqual(len(self.rows(self.apple)), 1)
        self.assertEqual((summary["embed_failures"], summary["files_not_embedded"]), (1, 1))

    def test_a_changed_file_that_fails_does_not_keep_its_old_text(self):
        self.scan()
        self.apple.write_text("The orchard has a quincewood gate.")
        self.emb.bad = ("gate",)
        self.scan()
        self.assertEqual(self.rows(self.apple), [])
        self.emb.bad = ()
        self.scan()
        self.assertEqual([r["text"] for r in self.rows(self.apple)],
                         ["apple\n\nThe orchard has a quincewood gate."])

    def test_a_search_reports_the_failure_instead_of_ranking_by_zeros(self):
        self.scan()
        self.emb.bad = ("lantern",)
        table = query.open_table()
        for mode in ("vector", "hybrid"):
            with self.subTest(mode), self.assertRaises(K.EmbeddingError):
                query.search(table, "lantern", mode=mode, emb=self.emb, rerank=False, xlang=False)
        hits = query.search(table, "lantern", mode="fts", rerank=False, xlang=False)
        self.assertEqual([h["path"] for h in hits], [str(self.plum)])

    def test_a_failed_translation_keeps_the_answers_and_searches_its_words(self):
        self.scan()

        def score(_query, ranked):
            for row, _ in ranked:
                row["rerank"] = 0.9

        pending = SimpleNamespace(result=lambda: "quincewood")
        with patch.object(query, "score_rerank", score), \
                patch.object(query, "translation_target", return_value=("ru", "en")), \
                patch.object(kb_translate, "start", return_value=pending), \
                patch.object(query, "XLANG_EXTRA", 5), \
                patch.object(query, "_dense_leg", wraps=query._dense_leg) as dense, \
                redirect_stderr(StringIO()) as err:
            for bad, legs in (((), 2), (("quincewood",), 1)):
                with self.subTest(bad):
                    self.emb.bad = bad
                    dense.reset_mock()
                    hits, translation = query.search_with_translation(
                        query.open_table(), "apple", emb=self.emb, xlang=True)
                    self.assertEqual({h["path"] for h in hits}, {str(self.apple), str(self.plum)})
                    self.assertEqual(translation, {"lang": "en", "text": "quincewood"})
                    self.assertEqual(dense.call_count, legs)
        self.assertIn("translation searched by words only", err.getvalue())
        self.emb.bad = ("apple",)
        with patch.object(query, "translation_target", return_value=None), \
                self.assertRaises(K.EmbeddingError):
            query.search(query.open_table(), "apple", emb=self.emb, rerank=False)


if __name__ == "__main__":
    unittest.main()
