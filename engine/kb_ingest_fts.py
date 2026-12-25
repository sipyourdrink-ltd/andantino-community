"""Build a model-free LanceDB full-text index from one approved local folder."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import selectors
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time


TABLE = "chunks"
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".org", ".adoc"}
BOOK_SUFFIXES = {".pdf", ".epub"}
MAX_EXTRACT_BYTES = 16 * 1024 * 1024
EXTRACT_TIMEOUT = 300
FORMAT_VERSION = 1


def selected_paths(root, selection, common):
    if selection is not None:
        entries = json.loads(selection.read_text(encoding="utf-8"))
        if not isinstance(entries, list) or any(not isinstance(item, str) or not item for item in entries):
            raise ValueError("The paths file must contain a JSON list of nonempty path strings.")
        paths = {root / item for item in entries}
        if any(path == root or not path.is_relative_to(root) or ".." in path.parts for path in paths):
            raise ValueError("Every selected path must be a file below the approved folder.")
        return sorted(paths)

    def unreadable(_error):
        raise ValueError("A directory in the approved folder could not be enumerated.")

    paths = []
    for folder, directories, files in os.walk(root, onerror=unreadable):
        base = Path(folder)
        directories[:] = [name for name in directories
                          if not exclusion(root, base / name, common, is_dir=True)
                          and not (base / name).is_symlink()]
        paths.extend(base / name for name in files)
    return sorted(paths)


def exclusion(root, path, common, *, is_dir=False):
    if common.RESTRICTED_PATH_RE.search(str(path)) or any(
        path.is_relative_to(prefix) for prefix in common.HARVEST_EXCLUDE_PREFIXES
    ):
        return "restricted-path"
    relative = path.relative_to(root)
    directories = relative.parts if is_dir else relative.parts[:-1]
    if any(name in common.HARVEST_EXCLUDE_DIRS or common.HARVEST_EXCLUDE_DIR_RE.match(name)
           for name in directories):
        return "excluded-directory"
    if not is_dir and common.credential_name_reason(path):
        return "name-flagged"
    return None


def source_state(path):
    """Detect a source change during a pass, including file replacement."""
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not-regular-file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def converted_text(command, unreadable):
    """Bound converter output and wall time before allocating a Python string."""
    deadline = time.monotonic() + EXTRACT_TIMEOUT
    data = bytearray()
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        try:
            with selectors.DefaultSelector() as pending:
                pending.register(child.stdout, selectors.EVENT_READ)
                while len(data) <= MAX_EXTRACT_BYTES:
                    delay = deadline - time.monotonic()
                    if delay <= 0 or not pending.select(delay):
                        return "", "extraction-timeout"
                    block = os.read(child.stdout.fileno(), 65536)
                    if not block:
                        break
                    data.extend(block)
                if len(data) > MAX_EXTRACT_BYTES:
                    return "", "extraction-limit"
            code = child.wait(timeout=max(0, deadline - time.monotonic()))
            if unreadable == "pdf-unreadable" and code == 3:
                return "", "pdf-encrypted-or-permission"
            if code:
                return "", unreadable
        except subprocess.TimeoutExpired:
            return "", "extraction-timeout"
        finally:
            if child.poll() is None:
                child.kill()
    text = data.decode("utf-8", errors="replace")
    return (text, None) if text.strip() else ("", "no-text-layer")


def extract(path, common):
    if path.suffix.lower() == ".epub":
        from kb_harvest import _unpacked_issue

        if issue := _unpacked_issue(path):
            return "", issue
        # Markdown retains heading structure and code while dropping raw HTML.
        return converted_text(["pandoc", "--sandbox", "-f", "epub", "-t",
                               "gfm-raw_html", "--wrap=none",
                               str(path)], "epub-unreadable")
    if path.suffix.lower() == ".pdf":
        return converted_text(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                              "pdf-unreadable")
    text, note = common.read_text_file(path)
    return (text, None) if text.strip() else ("", note if note != "read" else "empty-after-extract")


def rows_for_book(path, digest, mtime_ns, common):
    text, skip = extract(path, common)
    if skip:
        return [], skip, False
    if common.file_verdict(text)[0] == "exclude":
        return [], "credential-sweep", False
    title = path.stem.replace("-", " ").replace("_", " ")
    chunks = common.chunk_markdown(text, title=title, min_chars=0)
    truncated = len(chunks) > common.MAX_BOOK_CHUNKS
    rows = [{"path": str(path), "file_sha256": digest, "mtime": mtime_ns / 1e9,
             "chunk_idx": chunk.idx, "heading_path": chunk.heading_path, "text": chunk.text,
             "start_line": chunk.start_line, "root": "books"}
            for chunk in chunks[:common.MAX_BOOK_CHUNKS] if not common.chunk_is_dirty(chunk.text)]
    return rows, None if rows else "empty-after-chunking", truncated


def index_table(database):
    import pyarrow as pa

    schema = pa.schema([pa.field("path", pa.string()), pa.field("file_sha256", pa.string()),
                        pa.field("mtime", pa.float64()), pa.field("chunk_idx", pa.int32()),
                        pa.field("heading_path", pa.string()), pa.field("text", pa.string()),
                        pa.field("start_line", pa.int32()), pa.field("root", pa.string())])
    if TABLE not in database.list_tables().tables:
        return database.create_table(TABLE, schema=schema)
    table = database.open_table(TABLE)
    if not table.schema.equals(schema):
        raise ValueError("Choose a separate directory for the full-text index.")
    return table


def existing_rows(table):
    counts = Counter()
    for batch in table.to_lance().to_batches(columns=["path", "file_sha256"]):
        counts.update(zip(batch.column("path").to_pylist(), batch.column("file_sha256").to_pylist()))
    return counts


def sql_string(value):
    return "'" + value.replace("'", "''") + "'"


def write_jsonl(path, entries):
    with path.open("w", encoding="utf-8") as stream:
        for entry in entries:
            stream.write(json.dumps(entry, ensure_ascii=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publish(index, root, manifest, report, prior):
    import kb_readiness as readiness

    with tempfile.TemporaryDirectory(prefix=".fts-publish-", dir=index) as temp:
        staging = Path(temp)
        harvest = staging / "harvest"
        harvest.mkdir()
        write_jsonl(harvest / "manifest.jsonl", manifest)
        write_jsonl(harvest / "skipped.jsonl", [])
        write_jsonl(staging / "fts-ingest-report.jsonl", report)
        files = readiness.observed_files(staging, root)
        approved = {row["path"] for row in manifest if row.get("chunks", 0)}
        snapshot = readiness.complete(root, files, approved, prior)
        if snapshot.where is None:
            raise ValueError("The approved library exceeds the readiness scope limit.")
        readiness.save(staging, snapshot)
        (index / "harvest").mkdir(exist_ok=True)
        for name in ("harvest/manifest.jsonl", "harvest/skipped.jsonl", "fts-ingest-report.jsonl"):
            (staging / name).replace(index / name)
        sync_directory(index / "harvest")
        sync_directory(index)
        (staging / "library-readiness.json").replace(index / "library-readiness.json")
        sync_directory(index)


def inspect_source(root, path, common):
    suffix = path.suffix.lower()
    if reason := exclusion(root, path, common):
        return reason, None
    if suffix not in BOOK_SUFFIXES | TEXT_SUFFIXES:
        return "unsupported-format", None
    if "\n" in str(path) or "\r" in str(path):
        return "newline-in-name", None
    try:
        if path.resolve(strict=True) != path:
            return "symbolic-link", None
        state = source_state(path)
    except FileNotFoundError:
        return "missing-file", None
    except OSError:
        return "unreadable", None
    except (ValueError, RuntimeError):
        return "not-regular-file", None
    limit = {".epub": common.MAX_FULL_EPUB_BYTES, ".pdf": common.MAX_PDF_BYTES}.get(
        suffix, common.MAX_TEXT_BYTES)
    if state[2] > limit:
        return "oversize", state
    if not state[2]:
        return "empty", state
    return None, state


def scan(table, journal, root, paths, common):
    counts = existing_rows(table)
    stored_counts = Counter()
    for (name, _digest), count in counts.items():
        stored_counts[name] += count
    manifest, report, states = [], [], {}
    ready = set()
    resumed = 0

    for number, path in enumerate(paths, 1):
        path_string = str(path)
        suffix = path.suffix.lower()
        entry = {"path": path_string, "kind": suffix.lstrip(".")}
        reason, state = inspect_source(root, path, common)
        if state is not None:
            states[path] = state
        if reason is None:
            try:
                entry["sha256"] = common.sha256_file(path)
            except OSError:
                reason = "hash-error"
        if reason is None:
            digest = entry["sha256"]
            cached = journal.execute("SELECT truncated, chunks FROM files WHERE path=? AND sha=?",
                                     (path_string, digest)).fetchone()
            if cached and cached[1] and cached[1] == stored_counts[path_string] == counts[path_string, digest]:
                truncated, count = cached
                resumed += 1
            else:
                rows, reason, truncated = rows_for_book(path, digest, state[3], common)
                if path.resolve(strict=True) != path or source_state(path) != state:
                    raise ValueError("A source changed during indexing. Run the same command again.")
                if stored_counts[path_string]:
                    table.delete("path = " + sql_string(path_string))
                if rows:
                    table.add(rows)
                count = len(rows)
                with journal:
                    journal.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)",
                                    (path_string, digest, truncated, count))
            entry["chunks"] = count
            if count:
                ready.add(path_string)
            if truncated:
                report.append({"path": path_string, "reason": "chunk-limit", "chunks": count})
        if reason:
            entry["skip"] = reason
            report.append({"path": path_string, "reason": reason})
        if state is not None:
            manifest.append(entry)
        if number % 25 == 0:
            print(f"Processed {number}/{len(paths)} paths", file=sys.stderr, flush=True)

    for path, before in states.items():
        if path.resolve(strict=True) != path or source_state(path) != before:
            raise ValueError("A source changed during indexing. Run the same command again.")

    stale = sorted(stored_counts.keys() - ready)
    for start in range(0, len(stale), 100):
        table.delete("path IN (" + ", ".join(map(sql_string, stale[start:start + 100])) + ")")
    return manifest, report, resumed


def ingest(index, root, selection):
    import kb_common as K
    import kb_readiness as readiness
    import lancedb
    from lancedb.index import FTS

    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ValueError("The source must be an existing absolute directory without symlinks.")
    if not index.is_absolute() or index.resolve() != index or index.is_relative_to(root) or root.is_relative_to(index):
        raise ValueError("The index must be an absolute directory separate from the source.")
    if exclusion(root, root, K, is_dir=True):
        raise ValueError("The source is a restricted directory.")
    paths = selected_paths(root, selection, K)
    for suffix, tool in ((".epub", "pandoc"), (".pdf", "pdftotext")):
        if any(path.suffix.lower() == suffix for path in paths) and shutil.which(tool) is None:
            raise ValueError(f"{tool} is required for {suffix} extraction.")

    index.mkdir(parents=True, exist_ok=True)
    with (index / ".fts-ingest.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another writer is using this full-text index.") from exc
        state = index / ".fts-ingest.sqlite3"
        if not state.is_file() and any((index / name).exists() for name in ("lance", "library-readiness.json")):
            raise ValueError("Choose an empty directory or an index created by this command.")
        with closing(sqlite3.connect(state)) as journal:
            with journal:
                journal.execute("CREATE TABLE IF NOT EXISTS config (root TEXT, version INTEGER)")
                journal.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, sha TEXT, "
                                "truncated INTEGER, chunks INTEGER)")
                config = journal.execute("SELECT root, version FROM config").fetchone()
                if config is None:
                    journal.execute("INSERT INTO config VALUES (?, ?)", (str(root), FORMAT_VERSION))
                elif config != (str(root), FORMAT_VERSION):
                    raise ValueError("This index belongs to a different source folder or writer version.")
            database = lancedb.connect(str(index / "lance"))
            table = index_table(database)
            previous = readiness.load(index)
            (index / "library-readiness.json").unlink(missing_ok=True)
            sync_directory(index)
            manifest, report, resumed = scan(table, journal, root, paths, K)
            table.create_index("text", config=FTS(with_position=True, memory_limit=384,
                                                  num_workers=1, **K.fts_index_kwargs()))
            publish(index, root, manifest, report, previous)
    return {"mode": "fts", "ready": sum(bool(row.get("chunks")) for row in manifest),
            "chunks": sum(row.get("chunks", 0) for row in manifest), "resumed": resumed,
            "skipped": sum(item["reason"] != "chunk-limit" for item in report),
            "truncated": sum(item["reason"] == "chunk-limit" for item in report)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--paths-file", type=Path, help="JSON list of source paths relative to the approved folder")
    args = parser.parse_args()
    os.umask(0o077)
    # Python -I intentionally omits the script directory from the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    os.environ["KB_ROOT"] = str(args.index)
    try:
        result = ingest(args.index, args.root, args.paths_file)
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    except OSError:
        parser.exit(2, "Could not access the source or index. Verify the mounts and permissions.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
