"""Resume exact-model embeddings for one immutable, approved local FTS index."""

from __future__ import annotations

from collections import Counter
from contextlib import closing, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct

from andantino_hybrid import DIMENSIONS, contract as model_contract, validate_vector
import kb_readiness


IDENTITY_COLUMNS = ("path", "file_sha256", "chunk_idx", "text")
READINESS = "library-readiness.json"
REQUIRED_FILES = (READINESS, "harvest/manifest.jsonl", "harvest/skipped.jsonl")
OPTIONAL_FILES = ("harvest/manifest.ordered.jsonl", "harvest/candidates.jsonl", "fts-ingest-report.jsonl",
                  "preparation.json")
JOURNAL_VERSION = 2
MAX_BATCH = 256
MAX_SAMPLE = 200
MAX_CORPUS_SAMPLE = 2000
VECTOR = struct.Struct(f"<{DIMENSIONS}f")
DIGEST = re.compile(r"[0-9a-f]{64}")


def absolute_path(path):
    path = Path(path).absolute()
    if path.resolve() != path:
        raise ValueError("Choose a canonical local path without symlinks.")
    return path


def check_contract(value):
    if not isinstance(value, dict):
        raise ValueError("An exact embedding model contract is required.")
    expected = model_contract(value.get("gguf_sha256"), value.get("ollama_version"))
    if canonical_json(value) != canonical_json(expected):
        raise ValueError("An exact embedding model contract is required.")
    return expected


def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def file_signature(path):
    if path.resolve() != path:
        raise ValueError("Index metadata links are unsupported.")
    try:
        info = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Index metadata must be a regular file.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_private_cache(path):
    if file_signature(path) is None or path.stat().st_mode & 0o077:
        raise ValueError("Use a private vector journal file with permissions 0600.")


def decode_vector(blob):
    if not isinstance(blob, bytes) or len(blob) != VECTOR.size:
        raise ValueError("A committed vector has an invalid representation.")
    return validate_vector(list(VECTOR.unpack(blob)))


def check_limit(limit, maximum, label):
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f"{label} must be an integer from 1 to {maximum}.")


class SourceIndex:
    """Pin Lance's local table version and the exact approved scan artifacts."""

    def __init__(self, index):
        import lancedb

        self.index = absolute_path(index)
        lance_path = self.index / "lance"
        chunks = lance_path / "chunks.lance"
        if chunks.resolve() != chunks or not chunks.is_dir():
            raise ValueError("An existing local FTS chunks table is required.")
        for path in chunks.rglob("*"):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise ValueError("Lance links and special files are unsupported.")

        self.signatures = {}
        fingerprints = {}
        for name in (*REQUIRED_FILES, *OPTIONAL_FILES):
            path = self.index / name
            self.signatures[path] = signature = file_signature(path)
            if signature is None:
                if name in REQUIRED_FILES:
                    raise ValueError("A completed approved FTS scan is required.")
                continue
            with path.open("rb") as stream:
                fingerprints[name] = hashlib.file_digest(stream, "sha256").hexdigest()

        self.snapshot = kb_readiness.load(self.index)
        if self.snapshot is None or not self.snapshot.where:
            raise ValueError("A nonempty approved FTS scope is required.")
        self.folder = Path(self.snapshot.payload["folder"])

        table = lancedb.connect(str(lance_path)).open_table("chunks")
        self.dataset = table.to_lance()
        self.version = self.dataset.version
        schema = self.dataset.schema
        if "vector" in schema.names or not set(IDENTITY_COLUMNS).issubset(schema.names):
            raise ValueError("Choose the original model-free FTS index.")
        fts = [index for index in table.list_indices()
               if index.index_type == "FTS" and index.columns == ["text"]]
        if len(fts) != 1 or fts[0].num_unindexed_rows != 0:
            raise ValueError("A completed text index is required.")
        self.fts_details = fts[0].index_details

        versions = chunks / "_versions"
        # Lance stores either numbered v1 manifests or reverse-numbered v2 manifests.
        manifests = [versions / f"{self.version}.manifest",
                     versions / f"{2**64 - 1 - self.version:020d}.manifest"]
        present = [(path, signature) for path in manifests if (signature := file_signature(path))]
        if len(present) != 1:
            raise ValueError("Cannot identify the current local Lance manifest.")
        manifest, signature = present[0]
        self.signatures[manifest] = signature
        with manifest.open("rb") as stream:
            manifest_hash = hashlib.file_digest(stream, "sha256").hexdigest()

        self.total = self.dataset.count_rows()
        if not self.total or self.dataset.count_rows(filter=self.snapshot.where) != self.total:
            raise ValueError("The FTS table must consist entirely of approved rows.")
        self.published_counts = {}
        with (self.index / "harvest/manifest.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    row = json.loads(line)
                    if type(row.get("chunks")) is int and row["chunks"] > 0:
                        self.published_counts[row["path"]] = row["chunks"]
        self.provenance = {
            "source": hashlib.sha256(os.fsencode(self.index)).hexdigest(),
            "table_version": self.version, "table_manifest": manifest_hash,
            "scan_metadata": fingerprints, "rows": self.total,
        }
        self.assert_current()

    def assert_current(self):
        if (self.dataset.latest_version != self.version
                or any(file_signature(path) != signature for path, signature in self.signatures.items())):
            raise ValueError("The source index or approved scan changed. Start a new journal.")

    def row_ids(self, row):
        path, file_sha, chunk, text = (row[key] for key in IDENTITY_COLUMNS)
        if (not isinstance(path, str) or not Path(path).is_absolute()
                or not isinstance(file_sha, str) or not DIGEST.fullmatch(file_sha)
                or type(chunk) is not int or chunk < 0 or not isinstance(text, str) or not text):
            raise ValueError("An FTS row has an invalid identity.")
        coordinates = [path, file_sha, chunk]
        salt = self.snapshot.salt
        logical_id = hmac.digest(salt, b"location\0" + canonical_json(coordinates).encode(), "sha256").hex()
        text_hash = hashlib.sha256(text.encode()).hexdigest()
        opaque_id = hmac.digest(salt, b"embedding\0" + canonical_json([*coordinates, text_hash]).encode(),
                                "sha256").hex()
        return opaque_id, logical_id, text_hash

    def batches(self, columns=None, size=MAX_BATCH):
        return self.dataset.to_batches(columns=columns, batch_size=size, scan_in_order=True,
                                       batch_readahead=1, fragment_readahead=1)


class VectorJournal:
    """Expose only opaque IDs and text; keep every batch commit atomic."""

    def __init__(self, index, sqlite_cache, contract, *, read_only=False):
        self._contract = check_contract(contract)
        self.source = SourceIndex(index)
        self.cache = absolute_path(sqlite_cache)
        if self.cache.is_relative_to(self.source.index) or self.cache.is_relative_to(self.source.folder):
            raise ValueError("Keep the vector journal outside the source index and library.")
        if not read_only and file_signature(self.cache) is None:
            try:
                fd = os.open(self.cache, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        check_private_cache(self.cache)
        self._db = sqlite3.connect(self.cache.as_uri() + ("?mode=ro" if read_only else "?mode=rw"),
                                   uri=True, isolation_level=None, check_same_thread=not read_only)
        try:
            if read_only:
                # Lance consumes the Arrow reader on a worker thread. Keep its
                # read-only connection pinned to the same journal snapshot.
                self._db.execute("BEGIN")
                self._check_metadata()
            else:
                self._db.execute("PRAGMA synchronous=FULL")
                with self._transaction():
                    self._initialize()
        except BaseException:
            self.close()
            raise

    @property
    def contract(self):
        return self._contract.copy()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._db.close()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise

    def _metadata(self):
        return canonical_json({"version": JOURNAL_VERSION, "source": self.source.provenance,
                               "contract": self._contract})

    def _check_metadata(self):
        found = self._db.execute("SELECT value FROM metadata WHERE singleton = 1").fetchone()
        if found != (self._metadata(),):
            raise ValueError("Vector journal source snapshot or model contract differs.")
        if self._db.execute("SELECT count(*) FROM vectors").fetchone()[0] != self.source.total:
            raise ValueError("Vector journal row inventory differs from the source.")

    def _initialize(self):
        if self._db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'metadata'").fetchone():
            self._check_metadata()
            return
        if self._db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            raise ValueError("Choose a dedicated vector journal file.")
        self._db.execute("CREATE TABLE metadata (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                         "value TEXT NOT NULL)")
        self._db.execute("CREATE TABLE vectors (ordinal INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, "
                         "logical_id TEXT UNIQUE NOT NULL, text_sha256 TEXT NOT NULL, vector BLOB)")
        ordinal = 0
        per_source = Counter()
        for batch in self.source.batches(list(IDENTITY_COLUMNS)):
            entries = []
            for row in batch.to_pylist():
                entries.append((ordinal, *self.source.row_ids(row)))
                ordinal += 1
                per_source[row["path"]] += 1
            try:
                self._db.executemany("INSERT INTO vectors (ordinal, id, logical_id, text_sha256) "
                                     "VALUES (?, ?, ?, ?)", entries)
            except sqlite3.IntegrityError as exc:
                raise ValueError("The approved FTS table has duplicate chunk identities.") from exc
        if ordinal != self.source.total:
            raise ValueError("The FTS row inventory changed.")
        if (len(per_source) != self.source.snapshot.payload["ready"]
                or any(per_source[path] != count for path, count in self.source.published_counts.items())):
            raise ValueError("The FTS row inventory differs from the approved scan.")
        self.source.assert_current()
        self._db.execute("CREATE INDEX pending ON vectors(ordinal) WHERE vector IS NULL")
        self._db.execute("CREATE INDEX text_hash ON vectors(text_sha256, ordinal)")
        self._db.execute("INSERT INTO metadata VALUES (1, ?)", (self._metadata(),))

    def counts(self):
        self.source.assert_current()
        pending = self._db.execute("SELECT count(*) FROM vectors WHERE vector IS NULL").fetchone()[0]
        return {"total": self.source.total, "committed": self.source.total - pending, "pending": pending}

    def pending_batch(self, limit):
        check_limit(limit, MAX_BATCH, "Batch size")
        self.source.assert_current()
        pending = self._db.execute("SELECT ordinal, id FROM vectors WHERE vector IS NULL "
                                   "ORDER BY ordinal LIMIT ?", (limit,)).fetchall()
        return self._pending_response(pending)

    def pending_sample_batch(self, limit, sample_size=1000):
        """Return pending inputs at fixed, evenly spaced source ordinals."""
        check_limit(limit, MAX_BATCH, "Batch size")
        self.source.assert_current()
        _, pending = self._sample_positions(sample_size, committed=False, limit=limit)
        return self._pending_response(pending)

    def sample_counts(self, sample_size=1000):
        self.source.assert_current()
        size, pending = self._sample_positions(sample_size, committed=False, limit=MAX_CORPUS_SAMPLE)
        self.source.assert_current()
        return {"total": size, "committed": size - len(pending), "pending": len(pending)}

    def _sample_positions(self, sample_size, *, committed, limit):
        check_limit(sample_size, MAX_CORPUS_SAMPLE, "Corpus sample size")
        size = min(sample_size, self.source.total)
        predicate = "IS NOT NULL" if committed else "IS NULL"
        # Select the midpoint of each equal-width stratum using integer division.
        # That gives unique, stable ordinals even when the last stratum is short.
        positions = self._db.execute(
            "WITH RECURSIVE strata(i) AS (VALUES(0) UNION ALL SELECT i + 1 FROM strata WHERE i + 1 < ?) "
            "SELECT v.ordinal, v.id FROM strata JOIN vectors v ON v.ordinal = ((2 * i + 1) * ?) / (2 * ?) "
            "WHERE v.vector " + predicate + " ORDER BY v.ordinal LIMIT ?",
            (size, self.source.total, size, limit)).fetchall()
        return size, positions

    def _pending_response(self, pending):
        result = [{"id": opaque_id, "text": text} for opaque_id, text, _ in self._source_inputs(pending)]
        self.source.assert_current()
        return result

    def completed_sample(self, limit=MAX_SAMPLE, *, sample_size=None):
        """Return committed inputs and vectors, optionally spread across the corpus sample."""
        check_limit(limit, MAX_SAMPLE, "Sample size")
        self.source.assert_current()
        self._check_metadata()
        if sample_size is None:
            selected = self._db.execute("SELECT ordinal, id, vector FROM vectors WHERE vector IS NOT NULL "
                                        "ORDER BY ordinal LIMIT ?", (limit,)).fetchall()
        else:
            _, committed = self._sample_positions(sample_size, committed=True, limit=MAX_CORPUS_SAMPLE)
            count = min(limit, len(committed))
            ordinals = [committed[(2 * i + 1) * len(committed) // (2 * count)][0] for i in range(count)]
            slots = ", ".join("?" for _ in ordinals)
            selected = self._db.execute(
                "SELECT ordinal, id, vector FROM vectors WHERE ordinal IN (" + slots + ") ORDER BY ordinal",
                ordinals).fetchall() if ordinals else []
        positions = [(ordinal, opaque_id) for ordinal, opaque_id, _ in selected]
        result = []
        for (opaque_id, text, _), (_, _, blob) in zip(self._source_inputs(positions), selected, strict=True):
            result.append({"id": opaque_id, "text": text, "vector": decode_vector(blob)})
        self.source.assert_current()
        return result

    def _source_inputs(self, positions):
        if not positions:
            return
        rows = self.source.dataset.take([ordinal for ordinal, _ in positions],
                                        columns=list(IDENTITY_COLUMNS)).to_pylist()
        for (_, opaque_id), row in zip(positions, rows, strict=True):
            current_id, _, text_sha256 = self.source.row_ids(row)
            if current_id != opaque_id:
                raise ValueError("A journal row no longer matches its source identity.")
            yield opaque_id, row["text"], text_sha256

    def commit_batch(self, expected_ids, results):
        """Commit exact matching results; an identical retry is a no-op."""
        expected_ids = tuple(expected_ids)
        if (not 1 <= len(expected_ids) <= MAX_BATCH
                or any(not isinstance(item, str) or not DIGEST.fullmatch(item) for item in expected_ids)
                or len(set(expected_ids)) != len(expected_ids)):
            raise ValueError("Expected unique opaque IDs for a nonempty batch.")
        if not isinstance(results, (list, tuple)) or len(results) != len(expected_ids):
            raise ValueError("Expected one embedding per requested opaque ID.")
        packed = {}
        for result in results:
            if (not isinstance(result, dict) or set(result) != {"id", "vector"}
                    or not isinstance(result["id"], str) or result["id"] in packed):
                raise ValueError("Expected unique opaque IDs and one embedding per result.")
            packed[result["id"]] = VECTOR.pack(*validate_vector(result["vector"]))
        if set(packed) != set(expected_ids):
            raise ValueError("Embedding results do not match the requested opaque IDs.")

        with self._transaction():
            self.source.assert_current()
            for opaque_id, payload in packed.items():
                found = self._db.execute("SELECT vector FROM vectors WHERE id = ?", (opaque_id,)).fetchone()
                if found is None:
                    raise ValueError("An opaque ID does not belong to this journal.")
                if found[0] is None:
                    self._db.execute("UPDATE vectors SET vector = ? WHERE id = ?", (payload, opaque_id))
                elif found[0] != payload:
                    raise ValueError("An opaque ID already has a different embedding.")
            self.source.assert_current()

    def seed_completed(self, prior_cache):
        """Reuse exact-text embeddings from a complete private journal of this model."""
        prior_cache = absolute_path(prior_cache)
        check_private_cache(prior_cache)
        if prior_cache.samefile(self.cache):
            raise ValueError("Choose a different, completed vector journal to seed from.")
        self.source.assert_current()
        self._check_metadata()
        try:
            prior = sqlite3.connect(prior_cache.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            with closing(prior):
                prior.execute("BEGIN")
                self._check_seed(prior)
                return self._seed_batches(prior)
        except sqlite3.DatabaseError as exc:
            raise ValueError("Could not complete private vector journal seeding.") from exc

    def _check_seed(self, prior):
        row = prior.execute("SELECT value FROM metadata WHERE singleton = 1").fetchone()
        metadata = json.loads(row[0]) if row else {}
        if (not isinstance(metadata, dict) or type(metadata.get("version")) is not int
                or metadata["version"] != JOURNAL_VERSION):
            raise ValueError("The prior vector journal has an unsupported format version.")
        if canonical_json(metadata.get("contract")) != canonical_json(self._contract):
            raise ValueError("The prior vector journal has a different embedding contract.")
        source = metadata.get("source")
        total = source.get("rows") if isinstance(source, dict) else None
        if (type(total) is not int or total < 1
                or prior.execute("SELECT count(*) FROM vectors").fetchone()[0] != total
                or prior.execute("SELECT 1 FROM vectors WHERE vector IS NULL LIMIT 1").fetchone()):
            raise ValueError("The prior vector journal is incomplete.")

    def _seed_batches(self, prior):
        seeded, offset = 0, -1
        while True:
            self.source.assert_current()
            pending = self._db.execute(
                "SELECT ordinal, id, text_sha256 FROM vectors WHERE vector IS NULL AND ordinal > ? "
                "ORDER BY ordinal LIMIT ?", (offset, MAX_BATCH)).fetchall()
            if not pending:
                return seeded
            offset = pending[-1][0]
            digests = sorted({digest for _, _, digest in pending})
            slots = ", ".join("?" for _ in digests)
            matches = prior.execute(
                "SELECT text_sha256, vector FROM vectors WHERE ordinal IN ("
                "SELECT min(ordinal) FROM vectors WHERE text_sha256 IN (" + slots + ") GROUP BY text_sha256)",
                digests).fetchall()
            vectors = {}
            for digest, blob in matches:
                decode_vector(blob)
                vectors[digest] = blob
            if not vectors:
                continue
            selected = [(ordinal, opaque_id) for ordinal, opaque_id, digest in pending if digest in vectors]
            stored_digests = {opaque_id: digest for _, opaque_id, digest in pending}
            updates = []
            for opaque_id, _, digest in self._source_inputs(selected):
                if digest != stored_digests[opaque_id]:
                    raise ValueError("A seed digest no longer matches its source text.")
                updates.append((vectors[digest], opaque_id))
            with self._transaction():
                self.source.assert_current()
                changed = self._db.executemany("UPDATE vectors SET vector = ? WHERE id = ? AND vector IS NULL",
                                               updates)
                self.source.assert_current()
                seeded += changed.rowcount

    def vector_block(self, offset, count):
        """Read an ordered private block for the offline publisher."""
        return self._db.execute("SELECT ordinal, id, vector FROM vectors WHERE ordinal >= ? AND ordinal < ? "
                                "ORDER BY ordinal", (offset, offset + count)).fetchall()
