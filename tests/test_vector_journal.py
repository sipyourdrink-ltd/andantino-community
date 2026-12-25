"""Synthetic, offline coverage of the model-pinned journal and candidate publisher."""

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import lancedb
from lancedb.index import FTS
import pyarrow as pa


ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    from andantino_hybrid import DIMENSIONS, QueryVector, contract, index_matches
    import kb_attach_vectors
    import kb_ingest_fts
    import kb_query
    import kb_readiness
    from kb_vector_journal import VECTOR, VectorJournal


def unit(at):
    return [float(i == at) for i in range(DIMENSIONS)]


def results(rows):
    return [{"id": row["id"], "vector": unit(i)} for i, row in enumerate(rows)]


class VectorJournalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.index = self.root / "fts"
        self.source = self.root / "books"
        self.source.mkdir()
        (self.source / "orchard.md").write_text("# Northern orchard\n\nNectarine trees flower at sunrise.")
        (self.source / "warehouse.md").write_text("# Southern warehouse\n\nCrates hold blue marbles.")
        self.cache = self.root / "vectors.sqlite3"
        self.destination = self.root / "hybrid"
        self.model = contract("a" * 64, "1.2.3")
        kb_ingest_fts.ingest(self.index, self.source, None)

    def journal(self):
        return VectorJournal(self.index, self.cache, self.model)

    def complete_cache(self):
        with self.journal() as journal:
            rows = journal.pending_batch(2)
            journal.commit_batch([item["id"] for item in rows], results(rows))

    def source_table(self):
        return lancedb.connect(str(self.index / "lance")).open_table("chunks")

    def attach(self):
        return kb_attach_vectors.attach_vectors(self.index, self.cache, self.destination, self.model)

    def new_generation(self, *, change_warehouse=False):
        books = self.root / "new-books"
        books.mkdir()
        for path in self.source.glob("*.md"):
            (books / path.name).write_bytes(path.read_bytes())
        if change_warehouse:
            (books / "warehouse.md").write_text("# Southern warehouse\n\nCrates hold red buttons.")
        index = self.root / "new-fts"
        kb_ingest_fts.ingest(index, books, None)
        return VectorJournal(index, self.root / "new-vectors.sqlite3", self.model)

    def test_batch_round_trip_resumes_and_replays_without_text_in_cache(self):
        with self.journal() as journal:
            self.assertEqual(journal.counts(), {"total": 2, "committed": 0, "pending": 2})
            self.assertEqual(journal.completed_sample(), [])
            first = journal.pending_batch(1)
            self.assertEqual(set(first[0]), {"id", "text"})
            self.assertRegex(first[0]["id"], r"^[0-9a-f]{64}$")
            self.assertNotIn(str(self.source), json.dumps(first))
            journal.commit_batch([first[0]["id"]], results(first))
            self.assertEqual(journal.completed_sample(), [first[0] | {"vector": unit(0)}])
        self.assertNotIn(first[0]["text"].encode(), self.cache.read_bytes())
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o600)
        with self.journal() as journal:
            second = journal.pending_batch(2)
            self.assertEqual(len(second), 1)
            self.assertNotEqual(first[0]["id"], second[0]["id"])
            journal.commit_batch([first[0]["id"]], results(first))
            journal.commit_batch([second[0]["id"]], results(second))
            self.assertEqual(journal.pending_batch(2), [])
            self.assertEqual(journal.counts(), {"total": 2, "committed": 2, "pending": 0})
            self.assertEqual(journal.completed_sample(1), [first[0] | {"vector": unit(0)}])
            self.assertEqual(journal.completed_sample(), [
                first[0] | {"vector": unit(0)}, second[0] | {"vector": unit(0)},
            ])
            for bad_limit in (0, 201, True):
                with self.subTest(limit=bad_limit), self.assertRaisesRegex(ValueError, "Sample size"):
                    journal.completed_sample(bad_limit)
            with self.assertRaisesRegex(ValueError, "different embedding"):
                journal.commit_batch([first[0]["id"]], [{"id": first[0]["id"], "vector": unit(2)}])

    def test_invalid_batches_are_atomic(self):
        with self.journal() as journal:
            rows = journal.pending_batch(2)
            ids = [item["id"] for item in rows]
            valid = results(rows)
            bad = [
                valid[:1],
                [*valid[:1], {"id": ids[0], "vector": unit(1)}],
                [*valid[:1], {"id": "b" * 64, "vector": unit(1)}],
                [*valid[:1], {"id": ids[1], "vector": [0.0] * DIMENSIONS}],
                [*valid[:1], {"id": ids[1], "vector": [float("nan"), *unit(1)[1:]]}],
                [*valid[:1], {"id": ids[1], "vector": unit(1)[:-1]}],
            ]
            for items in bad:
                with self.subTest(result_count=len(items)), self.assertRaises(ValueError):
                    journal.commit_batch(ids, items)
                self.assertEqual(journal.counts()["committed"], 0)
            unknown = "f" * 64
            with self.assertRaisesRegex(ValueError, "does not belong"):
                journal.commit_batch([ids[0], unknown], [valid[0], {"id": unknown, "vector": unit(1)}])
            self.assertEqual(journal.counts()["committed"], 0)

    def test_corpus_sample_is_uniform_unique_and_resumes_the_same_set(self):
        for book in range(7):
            sections = [f"# Section {section}\n\nSynthetic orchard note {book}-{section}."
                        for section in range(6)]
            (self.source / f"guide-{book}.md").write_text("\n\n".join(sections))
        kb_ingest_fts.ingest(self.index, self.source, None)
        size = 9
        with self.journal() as journal:
            corpus = journal.pending_batch(256)
            expected = [corpus[(2 * i + 1) * len(corpus) // (2 * size)] for i in range(size)]
            self.assertEqual(len({row["id"] for row in expected}), size)
            self.assertGreaterEqual(len({row["text"].split(" > ")[0] for row in expected}), 6)
            self.assertEqual(journal.sample_counts(size), {"total": size, "committed": 0, "pending": size})
            self.assertEqual(journal.pending_sample_batch(256, 1000), corpus)
            first = journal.pending_sample_batch(3, size)
            self.assertEqual(first, expected[:3])
            self.assertEqual(journal.pending_sample_batch(3, size), first)
            journal.commit_batch([row["id"] for row in first], results(first))
            self.assertEqual(journal.sample_counts(size),
                             {"total": size, "committed": 3, "pending": size - 3})
        with self.journal() as journal:
            remaining = journal.pending_sample_batch(256, size)
            self.assertEqual(remaining, expected[3:])
            journal.commit_batch([row["id"] for row in remaining], results(remaining))
            self.assertEqual(journal.pending_sample_batch(256, size), [])
            self.assertEqual(journal.sample_counts(size), {"total": size, "committed": size, "pending": 0})
            self.assertEqual(journal.counts()["pending"], len(corpus) - size)
            parity = journal.completed_sample(3, sample_size=size)
            self.assertEqual([row["id"] for row in parity], [expected[i]["id"] for i in (1, 4, 7)])
            for value in (0, True, 2001):
                with self.subTest(sample_size=value), self.assertRaisesRegex(ValueError, "Corpus sample size"):
                    journal.pending_sample_batch(1, value)

    def test_model_and_source_changes_refuse_the_existing_journal(self):
        with self.journal() as journal:
            rows = journal.pending_batch(1)
            with self.assertRaisesRegex(ValueError, "exact embedding model contract"):
                VectorJournal(self.index, self.cache, {**self.model, "num_ctx": 4096})
            with self.assertRaisesRegex(ValueError, "source snapshot or model contract differs"):
                VectorJournal(self.index, self.cache, contract("b" * 64, "1.2.3"))

            self.source_table().create_index("text", config=FTS(with_position=True))
            with self.assertRaisesRegex(ValueError, "source index or approved scan changed"):
                journal.commit_batch([rows[0]["id"]], results(rows))
        with self.assertRaisesRegex(ValueError, "source snapshot or model contract differs"):
            self.journal()

    def test_readiness_rewrite_revokes_an_open_journal(self):
        path = self.index / "library-readiness.json"
        with self.journal() as journal:
            raw = json.loads(path.read_bytes())
            raw["payload"]["checked_at"] = "2030-01-01T00:00:00Z"
            path.write_text(json.dumps(raw))
            with self.assertRaisesRegex(ValueError, "approved scan changed"):
                journal.pending_batch(1)
            with self.assertRaisesRegex(ValueError, "approved scan changed"):
                journal.completed_sample()
        with self.assertRaisesRegex(ValueError, "source snapshot or model contract differs"):
            self.journal()

    def test_duplicate_source_identity_cannot_be_registered(self):
        table = self.source_table()
        table.add(table.to_arrow().slice(0, 1))
        table.create_index("text", config=FTS(with_position=True))
        with self.assertRaisesRegex(ValueError, "duplicate chunk identities"):
            self.journal()

    def test_missing_approved_source_cannot_be_registered(self):
        table = self.source_table()
        table.delete("path = '" + str(self.source / "warehouse.md").replace("'", "''") + "'")
        table.create_index("text", config=FTS(with_position=True))
        with self.assertRaisesRegex(ValueError, "inventory differs from the approved scan"):
            self.journal()

    def test_seeding_reuses_exact_text_across_different_scopes_and_ids(self):
        self.complete_cache()
        with self.journal() as prior:
            old = prior.completed_sample()
        previous_cache = self.cache.read_bytes()
        with self.new_generation(change_warehouse=True) as journal:
            self.assertEqual(journal.seed_completed(self.cache), 1)
            self.assertEqual(journal.seed_completed(self.cache), 0)
            self.assertEqual(journal.counts(), {"total": 2, "committed": 1, "pending": 1})
            [moved] = journal.completed_sample()
            self.assertEqual(moved["text"], old[0]["text"])
            self.assertEqual(moved["vector"], old[0]["vector"])
            self.assertNotEqual(moved["id"], old[0]["id"])
            [changed] = journal.pending_batch(2)
            self.assertIn("red buttons", changed["text"])
            journal.commit_batch([changed["id"]], [{"id": changed["id"], "vector": unit(6)}])
            self.assertEqual(journal.seed_completed(self.cache), 0)
            self.assertEqual(journal.completed_sample()[1]["vector"], unit(6))
        self.assertEqual(self.cache.read_bytes(), previous_cache)

    def test_seeding_refuses_incomplete_wrong_model_and_old_format(self):
        with self.journal(), self.new_generation() as journal:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                journal.seed_completed(self.cache)
            self.complete_cache()
            with sqlite3.connect(self.cache) as db:
                row = db.execute("SELECT value FROM metadata").fetchone()
                previous = json.loads(row[0])
                other = previous | {"contract": contract("b" * 64, "1.2.3")}
                db.execute("UPDATE metadata SET value = ?", (json.dumps(other),))
            with self.assertRaisesRegex(ValueError, "different embedding contract"):
                journal.seed_completed(self.cache)
            with sqlite3.connect(self.cache) as db:
                db.execute("UPDATE metadata SET value = ?", (json.dumps(previous | {"version": 1}),))
            with self.assertRaisesRegex(ValueError, "unsupported format"):
                journal.seed_completed(self.cache)
            self.assertEqual(journal.counts()["committed"], 0)

    def test_seeding_validates_private_file_and_rolls_back_invalid_vectors(self):
        self.complete_cache()
        with self.new_generation() as journal:
            self.cache.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private vector journal"):
                journal.seed_completed(self.cache)
            self.cache.chmod(0o600)
            with sqlite3.connect(self.cache) as db:
                db.execute("UPDATE vectors SET vector = ? WHERE ordinal = 1", (bytes(VECTOR.size),))
            with self.assertRaisesRegex(ValueError, "L2-normalized"):
                journal.seed_completed(self.cache)
            self.assertEqual(journal.counts()["committed"], 0)

    def test_seeding_detects_a_changed_destination_digest(self):
        self.complete_cache()
        with sqlite3.connect(self.cache) as db:
            digest = db.execute("SELECT text_sha256 FROM vectors WHERE ordinal = 1").fetchone()[0]
        with self.new_generation() as journal:
            with sqlite3.connect(journal.cache) as db:
                db.execute("UPDATE vectors SET text_sha256 = ? WHERE ordinal = 0", (digest,))
            with self.assertRaisesRegex(ValueError, "seed digest no longer matches"):
                journal.seed_completed(self.cache)
            self.assertEqual(journal.counts()["committed"], 0)

    def test_attach_requires_every_vector_and_rejects_corruption(self):
        with self.journal() as journal:
            self.assertEqual(journal.counts()["pending"], 2)
        with self.assertRaisesRegex(ValueError, "Every approved FTS chunk"):
            self.attach()
        self.assertFalse(self.destination.exists())
        self.complete_cache()
        with sqlite3.connect(self.cache) as db:
            db.execute("UPDATE vectors SET vector = ? WHERE ordinal = 0", (bytes(VECTOR.size),))
        with self.journal() as journal, self.assertRaisesRegex(ValueError, "L2-normalized"):
            journal.completed_sample()
        with self.assertRaisesRegex(Exception, "not finite and unit-normalized"):
            self.attach()
        self.assertFalse(self.destination.exists())

    def test_attach_preserves_rows_scope_and_supports_offline_hybrid_search(self):
        source = self.source_table()
        previous_version = source.version
        previous = source.to_arrow().to_pylist()
        previous_readiness = (self.index / "library-readiness.json").read_bytes()
        preparation = '{"version": 1, "cleaned": true}\n'
        (self.index / "preparation.json").write_text(preparation)
        self.complete_cache()
        self.destination.mkdir()
        self.assertEqual(self.attach(), {"mode": "hybrid", "chunks": 2})
        candidate = lancedb.connect(str(self.destination / "lance")).open_table("chunks")
        self.assertTrue(index_matches(self.destination, candidate, self.model))
        self.assertEqual(candidate.schema.field("vector").type, pa.list_(pa.float32(), DIMENSIONS))
        self.assertEqual(kb_readiness.load(self.destination), kb_readiness.load(self.index))
        self.assertEqual((self.destination / "library-readiness.json").read_bytes(), previous_readiness)
        self.assertEqual((self.destination / "preparation.json").read_text(), preparation)
        attached = candidate.to_arrow().to_pylist()
        self.assertEqual([{key: value for key, value in row.items() if key != "vector"}
                          for row in attached], previous)
        self.assertEqual([row["vector"] for row in attached], [unit(0), unit(1)])
        self.assertEqual(self.source_table().version, previous_version)
        self.assertNotIn("vector", self.source_table().schema.names)
        lexical = kb_query.search(candidate, "Nectarine", mode="fts", rerank=False, xlang=False)
        self.assertEqual(Path(lexical[0]["path"]).name, "orchard.md")
        hits, translation = kb_query.search_with_translation(
            candidate, "absentword", mode="hybrid", emb=QueryVector("absentword", unit(1)),
            rerank=False, xlang=False)
        self.assertIsNone(translation)
        self.assertEqual(Path(hits[0]["path"]).name, "warehouse.md")
        self.assertEqual(hits[0]["cosine"], 1.0)


if __name__ == "__main__":
    unittest.main()
