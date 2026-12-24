"""Long books in full: off by default, stored per folder. Synthetic books only.

PDF and EPUB readers are replaced by stubs that read the synthetic file as text,
so no converter, model or Ollama is needed.
"""

from contextlib import redirect_stdout
import hashlib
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
    return path.read_text(), "pandoc-epub"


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
        with (self.folder / "heavy-atlas.epub").open("w") as fh:
            fh.write(prose("atlas", 90_000))
            fh.write(" " * (4 * 1024 * 1024))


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


if __name__ == "__main__":
    unittest.main()
