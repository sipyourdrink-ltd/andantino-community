"""Build an offline hybrid index without modifying the approved FTS source."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


if __name__ == "__main__":
    # Python -I omits the script directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from andantino_hybrid import DIMENSIONS, contract as model_contract, index_matches
import kb_readiness
from kb_vector_journal import IDENTITY_COLUMNS, READINESS, VECTOR, VectorJournal, absolute_path


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def sync_file(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def fts_options(details):
    supported = ("with_position", "base_tokenizer", "language", "max_token_length",
                 "lower_case", "stem", "remove_stop_words", "ascii_folding",
                 "prefix_only", "block_size", "custom_stop_words")
    if not isinstance(details, dict) or not {"base_tokenizer", "with_position"}.issubset(details):
        raise ValueError("Cannot reproduce the source FTS tokenizer settings.")
    if any(details.get(key) for key in ("split_identifiers", "split_on_numerics", "preserve_original",
                                        "index_operators")):
        raise ValueError("The source uses unsupported FTS tokenizer settings.")
    options = {key: details[key] for key in supported if key in details}
    for key in ("min", "max"):
        if f"{key}_ngram_length" in details:
            options[f"ngram_{key}_length"] = details[f"{key}_ngram_length"]
    return options


def vector_batches(journal, schema):
    import numpy as np
    import pyarrow as pa

    offset = 0
    source = journal.source
    for batch in source.batches():
        entries = journal.vector_block(offset, batch.num_rows)
        if len(entries) != batch.num_rows:
            raise ValueError("The vector journal does not cover every source row.")
        payloads = []
        for row, (ordinal, opaque_id, payload) in zip(batch.select(list(IDENTITY_COLUMNS)).to_pylist(),
                                                      entries, strict=True):
            if (ordinal != offset or opaque_id != source.row_ids(row)[0]
                    or not isinstance(payload, bytes) or len(payload) != VECTOR.size):
                raise ValueError("A journal embedding is missing or has a different source identity.")
            payloads.append(payload)
            offset += 1
        matrix = np.frombuffer(b"".join(payloads), dtype="<f4").reshape(-1, DIMENSIONS)
        norms = np.linalg.norm(matrix, axis=1)
        if (not np.isfinite(matrix).all() or (np.abs(matrix) > 1).any()
                or not np.allclose(norms, 1, rtol=0, atol=1e-4)):
            raise ValueError("A journal embedding is not finite and unit-normalized.")
        values = pa.array(matrix.reshape(-1), type=pa.float32())
        vector = pa.FixedSizeListArray.from_arrays(values, DIMENSIONS)
        yield pa.RecordBatch.from_arrays([*batch.columns, vector], schema=schema)
    if offset != source.total:
        raise ValueError("The source row inventory changed during attachment.")
    source.assert_current()


def copy_metadata(journal, staging):
    source = journal.source
    metadata = source.provenance["scan_metadata"]
    (staging / "harvest").mkdir(mode=0o700)
    for name in metadata:
        if name != READINESS:
            shutil.copyfile(source.index / name, staging / name)
            sync_file(staging / name)
    stamp = staging / "hybrid.json"
    stamp.write_text(json.dumps(journal.contract, sort_keys=True) + "\n", encoding="utf-8")
    sync_file(stamp)
    sync_directory(staging / "harvest")
    sync_directory(staging)
    source.assert_current()

    # Readiness is the final file, and it appears only inside the unpublished stage.
    shutil.copyfile(source.index / READINESS, staging / READINESS)
    sync_file(staging / READINESS)
    sync_directory(staging)
    scope = kb_readiness.load(staging)
    if scope is None or scope != source.snapshot:
        raise ValueError("The candidate does not reproduce the approved scope.")


def attach_vectors(index, cache, destination, contract):
    import lancedb
    from lancedb.index import FTS
    import pyarrow as pa

    destination = absolute_path(destination)
    with VectorJournal(index, cache, contract, read_only=True) as journal:
        source = journal.source
        for protected in (source.index, source.folder, journal.cache):
            if destination.is_relative_to(protected) or protected.is_relative_to(destination):
                raise ValueError("Choose a separate empty candidate index directory.")
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ValueError("Choose a separate empty candidate index directory.")
        if journal.counts()["pending"]:
            raise ValueError("Every approved FTS chunk needs a validated embedding before attachment.")

        schema = source.dataset.schema.append(pa.field("vector", pa.list_(pa.float32(), DIMENSIONS),
                                                       nullable=False))
        with tempfile.TemporaryDirectory(prefix=".andantino-hybrid-", dir=destination.parent) as temp:
            staging = Path(temp) / "candidate"
            staging.mkdir(mode=0o700)
            reader = pa.RecordBatchReader.from_batches(schema, vector_batches(journal, schema))
            database = lancedb.connect(str(staging / "lance"))
            table = database.create_table("chunks", data=reader, schema=schema)
            if table.count_rows() != source.total or table.count_rows(filter=source.snapshot.where) != source.total:
                raise ValueError("The candidate does not reproduce the approved row inventory.")
            table.create_index("text", config=FTS(num_workers=1, memory_limit=384,
                                                  **fts_options(source.fts_details)))
            copy_metadata(journal, staging)
            if not index_matches(staging, table, journal.contract):
                raise ValueError("The candidate does not satisfy the pinned embedding contract.")
            source.assert_current()
            staging.replace(destination)
            sync_directory(destination.parent)
        return {"mode": "hybrid", "chunks": source.total}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--gguf-sha256", required=True)
    parser.add_argument("--ollama-version", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = attach_vectors(args.index, args.cache, args.destination,
                                model_contract(args.gguf_sha256, args.ollama_version))
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    except OSError:
        parser.exit(2, "Could not access the local source, journal, or candidate index.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
