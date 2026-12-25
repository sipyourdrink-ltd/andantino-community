"""Prepare an approved Linux FTS snapshot for embedding, leaving the original intact."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from kb_attach_vectors import fts_options, sync_directory, sync_file
from kb_vector_journal import READINESS, SourceIndex, absolute_path, canonical_json, file_signature


VERSION = 1
STAMP = "preparation.json"
CONTAINER = "META-INF/container.xml"
DC_TITLE = "{http://purl.org/dc/elements/1.1/}title"
# Match whole generated lines, never inline tags, indented examples or table cells.
DIV = re.compile(
    r'<div(?: id="[^"<>\s]+")? class="(?:book-sections-row-content|epub-source|'
    r'section chapter|section level[1-6](?: heading-[1-6])?)">'
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _xml(book, name, limit):
    info = book.getinfo(name)
    if info.file_size > limit or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError("Unsupported EPUB metadata")
    with book.open(info) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or b"\x00" in raw or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("Unsupported EPUB metadata")
    return ET.fromstring(raw.decode("utf-8-sig"))


def epub_title(path):
    """Only read bounded metadata members. Missing or ambiguous metadata is optional."""
    import kb_common as common

    try:
        with zipfile.ZipFile(path) as book:
            names = book.namelist()
            if names.count(CONTAINER) != 1:
                return None
            root = _xml(book, CONTAINER, 64 * 1024)
            packages = root.findall("./{*}rootfiles/{*}rootfile")
            if len(packages) != 1:
                return None
            name = packages[0].attrib["full-path"]
            if (PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts
                    or names.count(name) != 1):
                return None
            package = _xml(book, name, 2 * 1024 * 1024)
            titles = package.findall(f"./{{*}}metadata/{DC_TITLE}")
            if len(titles) != 1 or len(titles[0]):
                return None
            value = " ".join((titles[0].text or "").split())
    except (OSError, ValueError, RuntimeError, KeyError, ET.ParseError, zipfile.BadZipFile, zlib.error):
        return None
    if (not 1 <= len(value) <= 240 or not any(c.isalpha() for c in value)
            or value.casefold() in {"unknown", "untitled", "book", "ebook", "title"}
            or re.fullmatch(r"(?i)(?:isbn(?:-1[03])?\s*:?)?[\d Xx-]+", value)
            or any(c in "<>" or unicodedata.category(c).startswith("C") for c in value)
            or common.chunk_is_dirty(value)):
        return None
    return value


def clean_body(body):
    """Remove only balanced known wrapper pairs outside fenced code."""
    if not any(marker in body for marker in ("<div", "</div", "```", "~~~")):
        return body, 0
    keep = []
    fence = None
    depth = removed = 0
    for line in body.split("\n"):
        marker = FENCE.match(line)
        if fence:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = None
        elif marker:
            fence = marker[1]
        elif DIV.fullmatch(line):
            depth += 1
            removed += 1
            continue
        elif line == "</div>":
            if not depth:
                return None
            depth -= 1
            removed += 1
            continue
        elif "<div" in line or "</div" in line:
            # Unknown or mixed markup may own the next closing tag.
            if depth or (not line.startswith(("    ", "\t")) and line.count("<div") != line.count("</div")):
                return None
        keep.append(line)
    if fence or depth:
        return None
    return ("\n".join(keep).strip("\n") if removed else body), removed


def inspect_epubs(source):
    """Bind titles to the approved source bytes and identify split code fences."""
    import kb_common as common

    signatures, titles, uncertain = {}, {}, set()
    for batch in source.batches(["path", "file_sha256", "heading_path", "text"]):
        for row in batch.to_pylist():
            name = row["path"]
            if not name.lower().endswith(".epub"):
                continue
            if name not in titles:
                path = absolute_path(name)
                if not path.is_relative_to(source.folder):
                    raise ValueError("EPUB is outside the approved folder.")
                signatures[path] = signature = file_signature(path)
                if (not signature or signature[2] > common.MAX_FULL_EPUB_BYTES
                        or common.sha256_file(path) != row["file_sha256"]):
                    raise ValueError("EPUB changed since the approved scan.")
                titles[name] = epub_title(path)
                if file_signature(path) != signature:
                    raise ValueError("EPUB changed during metadata extraction.")
            # A long fenced block can span hard-wrapped chunks with no markers
            # in the middle. Leave the entire ambiguous section intact.
            text = row["text"]
            if ("```" in text or "~~~" in text) and clean_body(text) is None:
                uncertain.add((name, row["heading_path"]))
    source.assert_current()
    return signatures, titles, uncertain


def prepare_row(row, titles, uncertain, stats):
    name = row["path"]
    heading = row["source_heading_path"] = row["heading_path"]
    text = row["source_text"] = row["text"]
    if name not in titles:
        return
    stem = Path(name).stem.replace("-", " ").replace("_", " ")
    prefix = f"{heading}\n\n"
    if (not heading or not (heading == stem or heading.startswith(stem + " > "))
            or not text.startswith(prefix) or (name, heading) in uncertain):
        stats["uncertain_chunks"] += 1
        return
    result = clean_body(text[len(prefix):])
    if result is None or not result[0].strip():
        stats["uncertain_chunks"] += 1
        return
    body, removed = result
    title = titles[name] or stem
    updated = title + heading[len(stem):]
    if updated != heading or removed:
        row["text"] = updated + "\n\n" + body
        row["heading_path"] = updated
        stats["changed_chunks"] += 1
        stats["retitled_chunks"] += int(updated != heading)
        stats["div_lines_removed"] += removed


def prepared_batches(source, schema, titles, uncertain, stats):
    import pyarrow as pa

    for batch in source.batches():
        rows = batch.to_pylist()
        for row in rows:
            prepare_row(row, titles, uncertain, stats)
        stats["chunks"] += len(rows)
        yield pa.RecordBatch.from_pylist(rows, schema=schema)
    source.assert_current()


def publish_metadata(source, staging, stats):
    (staging / "harvest").mkdir(mode=0o700)
    for name in source.provenance["scan_metadata"]:
        if name != READINESS:
            shutil.copyfile(source.index / name, staging / name)
            sync_file(staging / name)
    fingerprint = hashlib.sha256(canonical_json(source.provenance).encode()).hexdigest()
    stamp = {"version": VERSION, "source_sha256": fingerprint, "counts": dict(stats)}
    (staging / STAMP).write_text(canonical_json(stamp) + "\n", encoding="utf-8")
    sync_file(staging / STAMP)
    sync_directory(staging / "harvest")
    sync_directory(staging)
    shutil.copyfile(source.index / READINESS, staging / READINESS)
    sync_file(staging / READINESS)
    sync_directory(staging)


def prepare(index, destination):
    import lancedb
    from lancedb.index import FTS
    import pyarrow as pa

    source = SourceIndex(index)
    destination = absolute_path(destination)
    schema = source.dataset.schema
    if (source.index / STAMP).exists() or {"source_text", "source_heading_path"}.intersection(schema.names):
        raise ValueError("Choose the original, unprepared FTS index.")
    for protected in (source.index, source.folder):
        if destination.is_relative_to(protected) or protected.is_relative_to(destination):
            raise ValueError("Choose a separate candidate directory.")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("The destination must be empty.")
    signatures, titles, uncertain = inspect_epubs(source)
    stats = Counter(chunks=0, epubs=len(titles), epubs_without_title=sum(t is None for t in titles.values()),
                    changed_chunks=0, retitled_chunks=0, div_lines_removed=0, uncertain_chunks=0)
    schema = schema.append(pa.field("source_text", pa.string())).append(
        pa.field("source_heading_path", pa.string()))
    with tempfile.TemporaryDirectory(prefix=".andantino-prepare-", dir=destination.parent) as temp:
        staging = Path(temp) / "candidate"
        staging.mkdir(mode=0o700)
        batches = prepared_batches(source, schema, titles, uncertain, stats)
        reader = pa.RecordBatchReader.from_batches(schema, batches)
        db = lancedb.connect(str(staging / "lance"))
        table = db.create_table("chunks", data=reader, schema=schema)
        if stats["chunks"] != source.total or table.count_rows() != source.total:
            raise ValueError("The prepared row count differs from the approved scan.")
        table.create_index("text", config=FTS(num_workers=1, memory_limit=384,
                                               **fts_options(source.fts_details)))
        publish_metadata(source, staging, stats)
        candidate = SourceIndex(staging)
        if candidate.snapshot != source.snapshot or candidate.total != source.total:
            raise ValueError("The prepared scope differs from the approved scan.")
        if any(file_signature(path) != sig for path, sig in signatures.items()):
            raise ValueError("An EPUB changed during preparation.")
        source.assert_current()
        staging.replace(destination)
        sync_directory(destination.parent)
    return {"mode": "fts", "preparation_version": VERSION, **stats}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    os.environ["KB_ROOT"] = str(args.index.absolute())
    try:
        result = prepare(args.index, args.destination)
    except Exception:
        # Native engine errors can include document paths or extracted text.
        parser.exit(2, "Could not prepare the candidate. Check the source scan, mounts and destination.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
