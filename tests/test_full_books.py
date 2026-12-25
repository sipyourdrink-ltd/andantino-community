"""Long books in full: off by default, stored per folder. Synthetic books only.

PDF and EPUB readers are replaced by stubs that read the synthetic file as text,
so no converter, model or Ollama is needed.
"""

from contextlib import redirect_stdout
from email.message import Message
import hashlib
import importlib.util
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_common as K
    import kb_harvest as harvest
    import kb_index as index
    import kb_query as query
    import kb_readiness as readiness
    import kb_serve as serve


def prose(tag, chars):
    """Numbered paragraphs, so every chunk differs and a cut point is visible."""
    out, size, n = [], 0, 0
    while size < chars:
        n += 1
        line = f"{tag} paragraph {n} tells how the orchard crew pruned the valley trees."
        out.append(line)
        size += len(line) + 2
    return "\n\n".join(out)


def pdf_pages(count, marks=()):
    marks = dict(marks)
    return "\f".join(prose(f"page{n}", 700) + marks.get(n, "") for n in range(1, count + 1))


def fake_meta(path):
    return {"pages": str(path.read_text().count("\f") + 1), "producer": "pdftex", "encrypted": "no"}


def fake_pdf(path, tier):
    pages = path.read_text().split("\f")
    return "\f".join(pages[:2] if tier == "library" else pages), "pdftotext"


def fake_office(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as book:
            return book.read("text.txt").decode(), "pandoc-epub"
    return path.read_text(), "pandoc-epub"


def heavy_epub(path, text, padding=4 * 1024 * 1024 + 1):
    """A zip over the 4 MB cap: the text and a block that stands for pictures."""
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("text.txt", text)
        book.writestr("picture.bin", bytes(padding))


REAL_EXTRACT_PDF = K.extract_pdf


def vector(text):
    digest = hashlib.sha256(text.encode()).digest()
    return [float(digest[0]), float(digest[1])]


class BookFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.kb = self.root / "kb"
        self.folder = self.root / "Orchard"
        self.folder.mkdir()
        self.embedded = []

        def encode(texts, kind="document"):
            self.embedded.extend(texts)
            return [vector(t) for t in texts]

        emb = SimpleNamespace(backend="test", name="test", dim=2, failed=0, encode=encode)
        work = self.kb / "harvest"
        self.enterContext(patch.multiple(
            K, KB_ROOT=self.kb, LANCE_DIR=self.kb / "lance", EMBEDDER_STAMP=self.kb / "model.json",
            Embedder=lambda *args: emb, pdf_meta=fake_meta, extract_pdf=fake_pdf,
            extract_office=fake_office))
        self.enterContext(patch.multiple(
            harvest, HARVEST=work, CANDIDATES=work / "candidates.jsonl",
            SKIPPED=work / "skipped.jsonl", MANIFEST=work / "manifest.jsonl", CACHE=work / "text"))
        self.enterContext(patch.object(index, "index_substitution", return_value=None))

    def write(self, name, text, folder=None):
        path = (folder or self.folder) / name
        path.write_text(text)
        return path

    def scan(self, folder=None, **options):
        """The same commands the app runs, in this process."""
        folder = folder or self.folder
        previous = readiness.load(self.kb)
        self.log = StringIO()
        for command in serve.index_commands(folder, self.kb, **options):
            module = harvest if command[1].endswith("kb_harvest.py") else index
            args = module._parser().parse_args(command[2:])
            with redirect_stdout(self.log):
                self.assertEqual(module.main(args), 0)
        files = readiness.observed_files(self.kb, folder)
        _, approved = serve.document_readiness(self.kb, files)
        readiness.save(self.kb, readiness.complete(folder, files, approved, previous))
        return serve.IndexJob(self.kb)

    def rows(self, path=None):
        rows = query.open_table().to_arrow().to_pylist()
        rows.sort(key=lambda r: (r["path"], r["chunk_idx"]))
        return [r for r in rows if path is None or r["path"] == str(path)]

    def cache_names(self):
        return sorted(p.name for p in (self.kb / "harvest/text").rglob("*") if p.is_file())

    def snapshot(self):
        """Everything "off" must keep: rows, vectors, cache names and schema."""
        kept = [
            {**{k: v for k, v in r.items() if k not in ("mtime", "path")},
             "path": Path(r["path"]).name}
            for r in self.rows()
        ]
        body = json.dumps(kept, sort_keys=True, ensure_ascii=False)
        return {
            "rows": {name: sum(r["path"] == name for r in kept) for name in {r["path"] for r in kept}},
            "digest": hashlib.sha256(body.encode()).hexdigest()[:16],
            "schema": query.open_table().schema.names,
            "cache": [n[:8] + n[64:] for n in self.cache_names()],
        }

    def library(self):
        self.write("long-novel.epub", prose("novel", 90_000) + "\n\nThe quincewood lantern stayed lit.")
        self.write("field-guide.pdf", pdf_pages(12, {9: "\n\nThe medlar ledger closed the season."}))
        self.write("note.txt", "Orchard sunrise in the northern valley.")
        self.write("harvest-log.txt", prose("log", 200_000) + "\n\nThe serviceberry tally.")
        heavy_epub(self.folder / "heavy-atlas.epub",
                   prose("atlas", 90_000) + "\n\nThe whitebeam survey.")

    def head(self):
        return [{k: v for k, v in r.items() if k not in ("depth", "mtime")}
                for r in self.rows() if not r.get("depth")]

    def extra(self, path=None):
        return [r for r in self.rows(path) if r.get("depth") == "extra"]

    def found(self, word):
        return sorted({Path(r["path"]).name for r in self.rows() if word in r["text"]})

    def assert_no_duplicates(self):
        keys = [(r["path"], r["chunk_idx"]) for r in self.rows()]
        self.assertEqual(len(keys), len(set(keys)))


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
class DefaultOffTests(BookFixture):
    def test_the_default_index_is_what_it_was_before_the_option(self):
        self.library()
        self.scan()
        self.assertEqual(self.snapshot(), GOLDEN)


# Recorded from 930efd8, before the option existed.
GOLDEN = {
    "rows": {"long-novel.epub": 33, "field-guide.pdf": 1, "harvest-log.txt": 34, "note.txt": 1},
    "digest": "8be7b977bc0a8031",
    "schema": ["path", "file_sha256", "mtime", "chunk_idx", "ocr_page", "ocr_revision",
               "heading_path", "text", "vector", "kind", "cluster", "start_line", "root",
               "domain", "project", "topic", "doc_kind", "status", "sensitivity", "origin",
               "also_at", "file_kind", "tier", "lang"],
    "cache": ["236e39bb.txt", "bc0d086e.txt", "d7e2acf7.txt", "da845bd8.txt"],
}


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
class FullBookTests(BookFixture):
    def test_on_indexes_the_rest_and_keeps_today_s_rows(self):
        self.library()
        self.scan()
        head = self.head()
        for word in ("quincewood", "medlar", "whitebeam"):
            self.assertEqual(self.found(word), [])
        self.embedded.clear()
        self.scan(full_books=True)
        self.assertEqual(self.found("quincewood"), ["long-novel.epub"])
        self.assertEqual(self.found("medlar"), ["field-guide.pdf"])
        self.assertEqual(self.found("whitebeam"), ["heavy-atlas.epub"])
        self.assertEqual(self.head(), head)
        # Only the added rows were embedded.
        self.assertEqual(len(self.embedded), len(self.extra()))
        self.assert_no_duplicates()

    def test_the_setting_is_stored_for_the_folder(self):
        self.library()
        self.scan(full_books=True)
        total = len(self.rows())
        self.embedded.clear()
        self.scan()
        self.assertEqual(len(self.rows()), total)
        self.assertEqual(self.embedded, [])
        other = self.root / "Vineyard"
        other.mkdir()
        self.write("long-story.epub", prose("story", 90_000), folder=other)
        self.scan(folder=other)
        self.assertEqual(self.extra(other / "long-story.epub"), [])
        self.assertEqual(len([r for r in self.rows() if "Orchard" in r["path"]]), total)

    def test_off_removes_the_added_rows_caches_and_old_versions(self):
        self.library()
        self.scan()
        head, caches = self.head(), self.cache_names()
        self.scan(full_books=True)
        self.assertGreater(len(self.cache_names()), len(caches))
        self.embedded.clear()
        self.scan(full_books=False)
        self.assertEqual(self.extra(), [])
        self.assertEqual(self.head(), head)
        self.assertEqual(self.embedded, [])
        self.assertEqual(self.cache_names(), caches)
        self.assertEqual(len(query.open_table().list_versions()), 1)

    def test_logs_and_text_files_keep_the_cut(self):
        self.library()
        for name in ("old.fb2", "old.mobi"):
            self.write(name, prose("old", 2_000))
        self.scan(full_books=True)
        self.assertEqual(self.found("serviceberry"), [])
        names = {Path(r["path"]).name for r in self.rows()}
        self.assertFalse(names & {"old.fb2", "old.mobi"})
        self.assertEqual({Path(r["path"]).suffix for r in self.extra()}, {".epub", ".pdf"})

    def test_a_blank_start_does_not_hide_the_rest_of_a_book(self):
        book = self.write("scanned-cover.pdf", "\f\f" + pdf_pages(8, {6: "\n\nThe sloe count."}))
        self.scan()
        self.assertEqual(self.found("sloe"), [])
        self.scan(full_books=True)
        self.assertEqual(self.found("sloe"), [book.name])
        self.scan(full_books=False)
        self.assertEqual(self.found("sloe"), [])

    def test_ocr_still_sees_the_first_two_pages_only(self):
        self.write("field-guide.pdf", pdf_pages(12))
        with patch.object(harvest.kb_ocr, "enrich", side_effect=lambda p, text, *a: (text, {})) as ocr:
            self.scan(full_books=True)
        ocr.assert_called_once()
        self.assertNotIn("page3 ", ocr.call_args.args[1])

    def test_a_secret_shaped_string_keeps_the_book_at_today_s_depth(self):
        token = "ghp_" + "Zq7" * 12
        book = self.write("cookbook.pdf", pdf_pages(12, {7: f"\n\nexport TOKEN={token}"}))
        self.scan()
        head = self.head()
        self.scan(full_books=True)
        self.assertEqual(self.head(), head)
        self.assertEqual(self.extra(book), [])
        manifest = (self.kb / "harvest/manifest.jsonl").read_text()
        self.assertIn('"full_issue": "credential-sweep"', manifest)
        self.assertNotIn(token, "".join(r["text"] for r in self.rows()))

    def test_a_book_excluded_at_the_start_leaves_no_cached_text(self):
        token = "ghp_" + "Zq7" * 12
        self.write("leaky.pdf", pdf_pages(12, {1: f"\n\nexport TOKEN={token}"}))
        self.write("note.txt", "Orchard sunrise in the northern valley.")
        self.scan(full_books=True)
        self.assertEqual({Path(r["path"]).name for r in self.rows()}, {"note.txt"})
        self.assertEqual(len(self.cache_names()), 1)

    def test_oversize_and_broken_files_are_skipped_with_a_reason(self):
        heavy_epub(self.folder / "too-big.epub", prose("big", 3_000), padding=9 * 1024 * 1024)
        heavy_epub(self.folder / "bomb.epub", prose("bomb", 3_000), padding=7 * 1024 * 1024)
        with (self.folder / "broken.epub").open("wb") as fh:
            fh.write(b"not a zip " * 500_000)
        self.write("note.txt", "Orchard sunrise in the northern valley.")
        with patch.multiple(K, MAX_FULL_EPUB_BYTES=8 * 1024 * 1024,
                            MAX_FULL_EPUB_UNPACKED=6 * 1024 * 1024):
            self.scan(full_books=True)
        self.assertEqual({Path(r["path"]).name for r in self.rows()}, {"note.txt"})
        work = self.kb / "harvest"
        rows = [json.loads(line) for name in ("manifest.jsonl", "skipped.jsonl")
                for line in (work / name).read_text().splitlines()]
        reasons = {Path(r["path"]).name: r.get("skip") or r.get("reason") for r in rows}
        self.assertEqual(reasons["too-big.epub"], "oversize")
        self.assertEqual(reasons["bomb.epub"], "oversize")
        self.assertEqual(reasons["broken.epub"], "unreadable")

    def test_a_book_stops_at_the_chunk_limit(self):
        self.write("long-novel.epub", prose("novel", 90_000))
        with patch.object(K, "MAX_BOOK_CHUNKS", 40):
            self.scan(full_books=True)
        self.assertEqual(len(self.rows()), 40)

    def test_added_text_that_cannot_be_embedded_leaves_the_first_part(self):
        self.write("long-novel.epub", prose("novel", 90_000) + "\n\nThe quincewood lantern stayed lit.")
        self.scan()
        head = self.head()
        real = K.Embedder()

        def misses(texts, kind="document"):
            return [None if "quincewood" in t else v for t, v in zip(texts, real.encode(texts))]

        failing = SimpleNamespace(backend="test", name="test", dim=2, failed=0, encode=misses)
        with patch.object(K, "Embedder", lambda *args: failing):
            self.scan(full_books=True)
        self.assertEqual(self.head(), head)
        self.assertEqual(self.extra(), [])
        self.scan()
        self.assertEqual(self.head(), head)
        self.assertEqual(self.found("quincewood"), ["long-novel.epub"])
        self.assert_no_duplicates()

    def test_an_interrupted_run_resumes_without_duplicates(self):
        for name in ("first", "second", "third"):
            self.write(f"{name}.epub", prose(name, 700_000))
        self.scan(full_books=True)
        whole = [(r["path"], r["chunk_idx"], r["text"]) for r in self.rows()]
        query.open_table().delete("true")
        real = K.Embedder()
        calls = []

        def stops(texts, kind="document"):
            calls.append(1)
            if len(calls) == 40:
                raise KeyboardInterrupt
            return real.encode(texts)

        failing = SimpleNamespace(backend="test", name="test", dim=2, failed=0, encode=stops)
        with patch.object(K, "Embedder", lambda *args: failing), self.assertRaises(KeyboardInterrupt):
            self.scan()
        stored = self.rows()
        self.assertTrue(0 < len(stored) < len(whole))
        counts = {p: sum(r["path"] == p for r in stored) for p in {r["path"] for r in stored}}
        for path, count in counts.items():
            self.assertEqual(count, sum(p == path for p, _, _ in whole), "a partial book")
        self.scan()
        self.assertEqual([(r["path"], r["chunk_idx"], r["text"]) for r in self.rows()], whole)


@unittest.skipUnless(importlib.util.find_spec("lancedb"), "requires the app's LanceDB")
class RankingTests(BookFixture):
    """Five books mention the word deep inside; three notes mention it once."""

    def setUp(self):
        super().setUp()
        for n in range(3):
            self.write(f"note{n}.txt", f"Note {n}: the lantern hangs by the north gate of the yard.")
        for n in range(5):
            deep = "\n\n" + "A lantern, a lantern and a lantern for the night shift. " * 8
            self.write(f"book{n}.epub", prose(f"book{n}", 70_000) + deep)
        self.scan(full_books=True)

    def search(self, k=4, scores=None, word="lantern", **options):
        def score(_query, ranked):
            for row, _ in ranked:
                row["rerank"] = scores(row)

        options = {"mode": "fts", "rerank": scores is not None, "xlang": False, **options}
        with patch.object(query, "score_rerank", score):
            hits = query.search(query.open_table(), word, k=k, **options)
        self.assertEqual(len(hits), len({h["path"] for h in hits}))
        self.assertFalse(any(key.startswith("_") for h in hits for key in h))
        return [Path(h["path"]).stem[:4] for h in hits], hits

    def test_notes_keep_half_of_the_results_without_a_reranker(self):
        kinds, _ = self.search()
        self.assertEqual(sorted(kinds), ["book", "book", "note", "note"])
        self.assertEqual(kinds[0], "note")
        # The stub vectors rank at random here, so compare with the option off:
        # the best two answers of that search must still be listed.
        _, on = self.search(mode="hybrid")
        self.scan(full_books=False)
        _, off = self.search(k=2, mode="hybrid")
        self.assertLessEqual({h["path"] for h in off}, {h["path"] for h in on})

    def test_notes_keep_half_when_the_reranker_prefers_the_books(self):
        def scores(row):
            return query.RERANK_SURE if "night shift" in row["text"] else query.RERANK_STRONG

        for mode in ("fts", "hybrid"):
            kinds, _ = self.search(scores=scores, mode=mode)
            self.assertEqual(kinds.count("note"), 2, mode)
            self.assertEqual(kinds[0], "book", mode)

    def test_books_take_every_slot_when_no_note_answers(self):
        def scores(row):
            return query.RERANK_SURE if "night shift" in row["text"] else query.RERANK_WEAK - 1

        kinds, _ = self.search(scores=scores, mode="hybrid")
        self.assertEqual(kinds, ["book"] * 4)
        kinds, hits = self.search(word="shift")
        self.assertEqual(kinds, ["book"] * 4)
        self.assertTrue(all("night shift" in h["text"] for h in hits))

    def test_a_deep_passage_wins_over_the_first_pages_of_its_own_book(self):
        def scores(row):
            return query.RERANK_SURE if "night shift" in row["text"] else query.RERANK_WEAK - 1

        _, hits = self.search(k=20, scores=scores, mode="hybrid")
        books = [h for h in hits if Path(h["path"]).suffix == ".epub"]
        self.assertEqual(len(books), 5)
        self.assertTrue(all("night shift" in h["text"] for h in books))

    def test_off_again_leaves_the_books_first_pages_only(self):
        self.scan(full_books=False)
        kinds, _ = self.search(k=8)
        self.assertEqual(kinds, ["note"] * 3)


class APITests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "Orchard"
        self.folder.mkdir()
        self.kb = self.root / "kb"
        self.kb.mkdir()

    def post(self, **extra):
        body = json.dumps({"folder": str(self.folder), **extra}).encode()
        request = object.__new__(serve.KBQueryHandler)
        request.path = "/api/index"
        request.headers = Message()
        request.headers["Content-Type"] = "application/json"
        request.headers["Content-Length"] = str(len(body))
        request.rfile = BytesIO(body)
        request._send_error = MagicMock()
        request._send_response = MagicMock()
        with patch.object(request, "_local_request_ok", return_value=True), \
             patch.object(request, "_authenticated", return_value=True), \
             patch.object(serve, "INDEX") as job:
            job.kb_root = self.kb
            request.do_POST()
        answer = request._send_error if request._send_error.called else request._send_response
        return answer.call_args.args[0], job.start.call_args_list

    def test_the_api_takes_a_true_or_false_and_nothing_else(self):
        for extra, choice in (({}, None), ({"full_books": True}, True),
                              ({"full_books": False}, False)):
            status, calls = self.post(**extra)
            self.assertEqual((status, calls[0].args), (202, (self.folder, choice)), extra)
        for value in (None, "on", "false", 1, 0, []):
            status, calls = self.post(full_books=value)
            self.assertEqual((status, calls), (400, []), value)

    def test_the_index_job_hands_the_choice_to_the_pipeline(self):
        unread = patch.object(serve.kb_readiness, "observed_files", side_effect=OSError)
        with unread, patch.object(serve, "count_documents", return_value=0), \
             patch.object(serve, "run_index_pipeline") as run:
            serve.IndexJob(self.kb)._run(self.folder, True)
        run.assert_called_once_with(self.folder, self.kb, True)

    def pipeline(self, choice=None):
        timed, untimed = [], []

        def run(command, **options):
            timed.append((command, options["timeout"]))

        with patch.object(serve.subprocess, "run", run), \
             patch.object(serve, "_run_untimed", untimed.append), \
             patch.object(serve, "_report_pdf_skips"):
            serve.run_index_pipeline(self.folder, self.kb, choice)
        return timed, untimed

    def test_without_the_option_every_step_keeps_its_hour(self):
        for choice in (None, False):
            timed, untimed = self.pipeline(choice)
            self.assertEqual(untimed, [])
            self.assertEqual(timed, [(command, 3600) for command in
                                     serve.index_commands(self.folder, self.kb, choice)])

    def test_reading_and_embedding_full_books_has_no_time_limit(self):
        for enabled in (self.folder, self.root, self.folder / "shelf"):
            (self.kb / K.FULL_BOOKS_SETTINGS).write_text(json.dumps([str(enabled)]))
            timed, untimed = self.pipeline()
            self.assertEqual([c[-2:] for c in untimed][0], ["--phase", "extract"], enabled)
            self.assertTrue(untimed[1][1].endswith("kb_index.py"), enabled)
            self.assertEqual(len(untimed), 2)
            self.assertEqual([c[c.index("--phase") + 1] for c, _ in timed],
                             ["walk", "dedup", "classify", "order"])
        (self.kb / K.FULL_BOOKS_SETTINGS).write_text(json.dumps([str(self.root / "Other")]))
        self.assertEqual(self.pipeline()[1], [])

    def test_a_failed_untimed_step_reports_like_a_timed_one(self):
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            serve._run_untimed([sys.executable, "-c", "import sys; sys.exit('no room')"])
        self.assertEqual(caught.exception.stderr.strip(), "no room")

    def test_stopping_the_server_stops_the_running_step(self):
        errors = []

        def work():
            try:
                serve._run_untimed([sys.executable, "-c", "import time; time.sleep(60)"])
            except subprocess.CalledProcessError as e:
                errors.append(e.returncode)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        deadline = time.monotonic() + 20
        while not serve.UNTIMED_CHILDREN and time.monotonic() < deadline:
            time.sleep(0.01)
        self.addCleanup(lambda: [c.kill() for c in list(serve.UNTIMED_CHILDREN)])
        # Only the server module sees the stubs: terminate() needs the real os.kill.
        with patch.object(serve, "os") as own, patch.object(serve, "signal") as signals:
            serve.stop_server(signal.SIGTERM, None)
        worker.join(20)
        self.assertEqual(errors, [-signal.SIGTERM])
        signals.signal.assert_called_once_with(signal.SIGTERM, signals.SIG_DFL)
        own.kill.assert_called_once_with(own.getpid.return_value, signal.SIGTERM)


class PDFReaderTests(unittest.TestCase):
    def test_a_full_read_asks_both_readers_for_every_page(self):
        with patch.object(K, "_use_pdfkit", return_value=False), \
             patch.object(K, "_run", return_value=(0, "text")) as run:
            REAL_EXTRACT_PDF(Path("book.pdf"), "full")
            self.assertNotIn("-l", run.call_args.args[0])
            REAL_EXTRACT_PDF(Path("book.pdf"), "library")
            self.assertIn("-l", run.call_args.args[0])
        with patch.object(K, "_use_pdfkit", return_value=True), \
             patch.object(K, "_pdfkit", return_value={"text": "text"}) as kit:
            REAL_EXTRACT_PDF(Path("book.pdf"), "full")
            self.assertEqual(kit.call_args.args[1], "full")
        self.assertIn('args[1] === "library" ? Math.min(2, doc.pageCount) : doc.pageCount', K._PDFKIT)


if __name__ == "__main__":
    unittest.main()
