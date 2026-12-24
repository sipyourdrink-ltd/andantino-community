#!/usr/bin/env python3
"""Andantino local document engine."""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kb-root", help="absolute index directory (overrides KB_ROOT)")
    ap.add_argument("--rebuild", action="store_true", help="drop the table first")
    ap.add_argument("--backend", default="auto", choices=["auto", "ollama", "st"])
    ap.add_argument("--batch", type=int, default=24)
    ap.add_argument("--workers", type=int, default=1,
                    help="concurrent embed requests (the local runner answers "
                         "several at once; one stream leaves the GPU idle "
                         "between batches)")
    ap.add_argument("--root", action="append", help="override corpus roots")
    ap.add_argument("--report", help="write a JSON report here")
    ap.add_argument("--manifest", help="corpus from a harvest manifest (JSONL)")
    ap.add_argument("--labels",
                    help="manifest to take LABELS from (defaults to --manifest). "
                         "Lets a small ingest slice still relabel the whole "
                         "table from the full manifest.")
    ap.add_argument("--relabel", action="store_true",
                    help="rewrite the metadata columns of existing rows from "
                         "--labels, reusing their vectors (no re-embedding)")
    ap.add_argument("--only-paths",
                    help="re-embed exactly the files listed here (one absolute "
                         "path per line), hash unchanged or not; nothing else "
                         "is touched and no stale rows are pruned")
    ap.add_argument("--skipped",
                    help="skip log of the folder walk; rows of linked files it "
                         "found outside the folder are deleted")
    ap.add_argument("--allow-large-prune", action="store_true",
                    help="allow a prune of more than 2 %% of the table or 500 rows "
                         "(refused by default; look at --dry-run first)")
    ap.add_argument("--allow-mixed-embedder", action="store_true",
                    help="permit adding rows with a different embedder than the "
                         "rows already in the table (almost never right)")
    ap.add_argument("--fts-only", action="store_true",
                    help="rebuild only the FTS index on the existing table, "
                         "using KB_FTS_LANG; no corpus walk, no embedding, "
                         "no prune, no ANN step")
    return ap


if __name__ == "__main__":
    import kb_runtime

    _cli_args = kb_runtime.parse_cli_args(_parser())

import kb_common as K
import kb_scrub as S

SCHEMA_FIELDS = [
    "path",
    "file_sha256",
    "mtime",
    "chunk_idx",
    "ocr_page",
    "ocr_revision",
    "heading_path",
    "text",
    "vector",
    "kind",
    "cluster",
    "start_line",
    "root",
]

META_FIELDS = [
    "domain",
    "project",
    "topic",
    "doc_kind",
    "status",
    "sensitivity",
    "origin",
    "also_at",
    "file_kind",
    "tier",
    "lang",
]

def sql_str(value: str) -> str:

    return "'" + value.replace("'", "''") + "'"

def _meta(row: dict | None, clean=None) -> dict:

    r = row or {}
    also = r.get("also_at") or []
    topic = r.get("topic", "")
    return {
        "domain": r.get("domain", ""),
        "project": r.get("project", ""),
        "topic": clean(topic) if clean else topic,
        "doc_kind": r.get("doc_kind", ""),
        "status": r.get("status", ""),
        "sensitivity": r.get("sensitivity", ""),
        "origin": r.get("origin", ""),
        "also_at": ";".join(also) if isinstance(also, list) else str(also),
        "file_kind": r.get("kind", ""),
        "tier": r.get("tier", ""),
        "lang": r.get("lang", ""),
    }

def _table(db, dim: int):
    import pyarrow as pa

    schema = pa.schema(
        [
            pa.field("path", pa.string()),
            pa.field("file_sha256", pa.string()),
            pa.field("mtime", pa.float64()),
            pa.field("chunk_idx", pa.int32()),
            pa.field("ocr_page", pa.int32()),
            pa.field("ocr_revision", pa.string()),
            pa.field("heading_path", pa.string()),
            pa.field("text", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), dim)),
            pa.field("kind", pa.string()),
            pa.field("cluster", pa.string()),
            pa.field("start_line", pa.int32()),
            pa.field("root", pa.string()),
        ]
        + [pa.field(f, pa.string()) for f in META_FIELDS]
    )
    if K.TABLE in db.table_names():
        return db.open_table(K.TABLE)
    return db.create_table(K.TABLE, schema=schema)

def verify_embedder(tbl, emb) -> None:

    try:
        saved = json.loads(K.EMBEDDER_STAMP.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(
            "Cannot verify the embedding model of the existing index. "
            "Restore its matching metadata or build a separate index."
        ) from error
    expected = {"backend": emb.backend, "model": emb.name, "dim": emb.dim}
    if (saved != expected or type(saved["dim"]) is not int
            or tbl.schema.field("vector").type.list_size != emb.dim):
        raise SystemExit(
            "The existing index uses a different embedding model or dimension. "
            "Use its original model or build a separate index."
        )

def in_scanned_roots(path: str | Path, roots=None) -> bool:

    p = Path(path)
    for r in roots or K.CORPUS_ROOTS:
        r = Path(r)
        if p == r or r in p.parents:
            return True
    return False

def is_walk_row(path: str | Path, roots=None) -> bool:

    return (Path(path).suffix.lower() in K.TEXT_SUFFIXES
            and in_scanned_roots(path, roots))

PRUNE_MAX_ROWS = 500
PRUNE_MAX_FRACTION = 0.02

def prune_refusal(prune_rows: int, total_rows: int, allow: bool) -> str | None:

    if allow or prune_rows == 0:
        return None
    if prune_rows > PRUNE_MAX_ROWS or prune_rows > PRUNE_MAX_FRACTION * total_rows:
        return (f"{prune_rows} rows of {total_rows} would be pruned (limit: "
                f"{PRUNE_MAX_ROWS} rows or {PRUNE_MAX_FRACTION:.0%} of the table). "
                f"Check with --dry-run, then pass --allow-large-prune to proceed.")
    return None

def index_substitution():

    if K.KB_ROOT != K.KB_ROOT_DEFAULT and S.SCRUB_DIR == S.HOME_CONFIG:
        return None
    return S.index_scrubber()

def _index_key(sha: str, revision: str | None) -> str:
    """Track derived content separately. Readiness still compares original file bytes."""
    return f"{sha}/{revision}" if revision else sha


def _chunks(text: str, title: str, row: dict | None):
    """Keep the ordinary chunker, but never merge native and OCR page excerpts."""
    pages = set((row or {}).get("ocr_pages") or ())
    if not pages:
        yield from K.chunk_markdown(text, title=title)
        return
    offset = index = 0
    for number, body in enumerate(text.split("\f"), 1):
        for chunk in K.chunk_markdown(body, title=title):
            chunk.idx = index
            chunk.start_line += offset
            chunk.meta["ocr_page"] = number if number in pages else None
            yield chunk
            index += 1
        # A form feed is a line break even when the page is empty.
        offset += body.count("\n") + 1


def _extra_chunks(row: dict | None, title: str, head: str, taken: int) -> list:
    """What the full-books option adds to a book: everything past today's reach."""
    if not row or not row.get("full"):
        return []
    body = ""
    if row.get("kind") == "pdf":
        if row.get("extra_cache"):
            body = Path(row["extra_cache"]).read_text(encoding="utf-8")
    elif row.get("kind") == "epub" and row.get("cache"):
        if _over_cap(row):
            body = Path(row["cache"]).read_text(encoding="utf-8")
        elif row.get("tier") == "bulk":
            text = Path(row["cache"]).read_text(encoding="utf-8")
            if len(text) > BULK_HEAD_CHARS:
                body = text[BULK_HEAD_CHARS - K.OVERLAP_CHARS:]
    if not body:
        return []
    chunks = K.chunk_markdown(body, title=title)[: max(0, K.MAX_BOOK_CHUNKS - taken)]
    lines = head.count("\n")
    for offset, chunk in enumerate(chunks):
        chunk.idx = taken + offset
        chunk.start_line += lines
    return chunks

def _over_cap(row: dict) -> bool:
    """An EPUB that is read at all only because the option raises the size cap."""
    return row.get("kind") == "epub" and row.get("size", 0) > K.MAX_TEXT_BYTES

def load_extra(tbl) -> dict[str, str]:
    """Paths holding rows the option added, with the file hash of each."""
    if "depth" not in tbl.schema.names or not tbl.count_rows():
        return {}
    found: dict[str, str] = {}
    for b in tbl.to_lance().to_batches(columns=["path", "file_sha256", "depth"]):
        for r in b.to_pylist():
            if r["depth"] == "extra":
                found[r["path"]] = r["file_sha256"]
    return found

def drop_extra_caches(tbl, shas: set[str]) -> None:
    """Remove the text cached for rows the option added and that are gone now."""
    for sha in shas:
        where = f"file_sha256 = {sql_str(sha)}"
        folder = K.KB_ROOT / "harvest" / "text" / sha[:2]
        if not tbl.count_rows(filter=f"{where} AND depth = 'extra'"):
            (folder / f"{sha}.extra.txt").unlink(missing_ok=True)
        # A file with no rows left was indexed only because of the option.
        if not tbl.count_rows(filter=where):
            (folder / f"{sha}.txt").unlink(missing_ok=True)

def load_have(tbl) -> tuple[dict[str, str], dict[str, int]]:

    have: dict[str, str] = {}
    rows: dict[str, int] = {}
    if tbl.count_rows():
        columns = ["path", "file_sha256"]
        if "ocr_revision" in tbl.schema.names:
            columns.append("ocr_revision")
        for b in tbl.to_lance().to_batches(columns=columns):
            for r in b.to_pylist():
                p = r["path"]
                have[p] = _index_key(r["file_sha256"], r.get("ocr_revision"))
                rows[p] = rows.get(p, 0) + 1
    return have, rows

UNREAD_REASONS = ("too-big", "stat-error", "read-error")

def unread_paths(excluded) -> set[str]:

    return {str(p) for p, r in excluded if r.split(":")[0] in UNREAD_REASONS}

def plan_changes(kept_map: dict, have: dict[str, str], meta_by_path: dict[str, dict],
                 roots=None, *, prune: bool, only: set[str] | None = None,
                 keep: set[str] = frozenset()):

    added, updated = [], []
    for sp, (p, text) in kept_map.items():
        sha = meta_by_path[sp]["sha256"] if sp in meta_by_path else K.sha256_file(p)

        if sp not in have:
            added.append((p, text, sha))
        elif have[sp] != _index_key(sha, meta_by_path.get(sp, {}).get("ocr_revision")) or only is not None:
            updated.append((p, text, sha))
    gone = ([p for p in have
             if p not in kept_map and p not in keep and is_walk_row(p, roots)]
            if prune else [])
    return added, updated, gone

def _print_dry_run_plan(added, updated, gone, gone_rows: int, left_alone: int) -> None:
    def block(label: str, paths: list[str], extra: str = "") -> None:
        print(f"{label}: {len(paths)} files{extra}")
        for p in paths[:20]:
            print(f"  {p}")
        if len(paths) > 20:
            print(f"  (+{len(paths) - 20} more)")

    block("add", [str(p) for p, _, _ in added])
    block("update", [str(p) for p, _, _ in updated])
    block("prune", sorted(gone), f" ({gone_rows} rows)")
    print(f"left alone: {left_alone} stored files this walk did not produce")

BULK_HEAD_CHARS = 60_000

def load_manifest(path: Path) -> list[dict]:

    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("skip") or r.get("dup_of"):
            continue
        if not r.get("cache") and not r.get("extra_cache"):
            continue
        rows.append(r)
    return rows

def outside_links(skip_log: Path) -> set[str]:
    """Paths the folder walk refused because they link out of the folder."""
    rows = (json.loads(line)
            for line in skip_log.read_text(encoding="utf-8").split("\n") if line.strip())
    return {r["path"] for r in rows if r.get("reason") == "symlink-outside-folder"}

def read_path_list(path: Path) -> set[str]:

    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.add(str(Path(line).expanduser()))
    return out

def _fallback_labels(path: str) -> dict:

    import kb_harvest as H

    row = {"path": path, "mtime": 0.0, "kind": Path(path).suffix.lstrip(".") or "noext",
           "origin": "corpus-v1"}
    for pat, dom, proj in H.DOMAIN_RULES_C:
        if pat.search(path):
            row["domain"], row["project"] = dom, proj
            break
    else:
        row["domain"], row["project"] = "unsorted", "-"
    for pat, dk in H.DOC_KIND_RULES_C:
        if pat.search(path):
            row["doc_kind"] = dk
            break
    else:
        row["doc_kind"] = "note"
    row["status"] = "archive" if H.ARCHIVE_RE.search(path) else "stale"
    row["sensitivity"] = H._sensitivity(path, "")
    row["tier"] = "full"
    return row

def migrate_schema(db, tbl, dim: int, meta_by_path: dict[str, dict],
                   force: bool = False, clean=None, depth: bool = False):

    import pyarrow as pa

    have_cols = set(tbl.schema.names)
    # A relabel may refer to a newer harvest. Only a successful re-embedding
    # can update OCR provenance, so carry existing values and backfill nulls.
    ocr_fields = [pa.field("ocr_page", pa.int32()), pa.field("ocr_revision", pa.string())]
    missing = [f for f in ocr_fields if f.name not in have_cols]
    missing_meta = [name for name in META_FIELDS if name not in have_cols]
    if depth and "depth" not in have_cols:
        # Only an index that has used the full-books option gets this column.
        missing.append(pa.field("depth", pa.string()))
    if not missing and not missing_meta and not force:
        return tbl, 0
    tmp = f"{K.TABLE}__migrating"
    if tmp in db.table_names():
        db.drop_table(tmp)
    schema = pa.schema(
        [tbl.schema.field(n) for n in tbl.schema.names]
        + [pa.field(f, pa.string()) for f in missing_meta]
        + missing
    )
    new = db.create_table(tmp, schema=schema)
    moved = 0
    buf: list[dict] = []
    for b in tbl.to_lance().to_batches():
        for rec in b.to_pylist():
            src = meta_by_path.get(rec["path"])
            if src is not None:
                rec.update(_meta(src, clean))
            elif missing_meta:
                # A folder scan supplies only its own labels. Retained rows
                # need fallback values only for columns added by this upgrade.
                fallback = _meta(_fallback_labels(rec["path"]), clean)
                rec.update({name: fallback[name] for name in missing_meta})
            for field in missing:
                rec[field.name] = None
            if not rec.get("lang"):
                rec["lang"] = K.detect_lang(rec.get("text") or "")
            if not rec.get("root"):
                rec["root"] = (src or {}).get("root", "")
            buf.append(rec)
            if len(buf) >= 4000:
                new.add(buf)
                moved += len(buf)
                buf = []
    if buf:
        new.add(buf)
        moved += len(buf)

    src_rows = tbl.count_rows()
    if moved != src_rows or new.count_rows() != src_rows:
        raise RuntimeError(
            f"schema migration copied {moved}/{src_rows} rows "
            f"({new.count_rows()} in the new table) — refusing to drop the "
            f"original; the copy is in table {tmp!r}"
        )
    db.drop_table(K.TABLE)

    final = db.create_table(K.TABLE, schema=schema)
    buf = []
    for b in new.to_lance().to_batches():
        buf.extend(b.to_pylist())
        if len(buf) >= 4000:
            final.add(buf)
            buf = []
    if buf:
        final.add(buf)
    if final.count_rows() != src_rows:
        raise RuntimeError(
            f"schema migration wrote {final.count_rows()}/{src_rows} rows back "
            f"— the intact copy is in table {tmp!r}, not dropping it"
        )
    db.drop_table(tmp)
    return final, moved

def plan(roots=None):

    kept, excluded, dirty = [], [], []
    for path, reason in K.iter_corpus(roots):
        if reason:
            excluded.append((path, reason))
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            excluded.append((path, f"read-error:{exc.__class__.__name__}"))
            continue
        verdict, findings = K.file_verdict(text)
        if verdict == "exclude":
            rules = sorted({f.rule for f in findings if f.kind == "high"})
            dirty.append((path, ",".join(rules)))
            continue
        kept.append((path, text))
    return kept, excluded, dirty

def main(args: argparse.Namespace | None = None) -> int:
    if args is None:
        args = _parser().parse_args()

    if args.fts_only:
        import lancedb
        K.LANCE_DIR.mkdir(parents=True, exist_ok=True)
        db = lancedb.connect(str(K.LANCE_DIR))
        if K.TABLE not in db.table_names():
            raise SystemExit(f"table {K.TABLE!r} not found in {K.LANCE_DIR} (exit 2)")
        tbl = db.open_table(K.TABLE)
        fts_kwargs = K.fts_index_kwargs()
        print(f"rebuilding FTS index on text with {fts_kwargs}")
        tbl.create_fts_index("text", replace=True, with_position=True, **fts_kwargs)
        print(f"table rows: {tbl.count_rows()}")
        return 0

    roots = [Path(r).expanduser() for r in args.root] if args.root else None
    t0 = time.time()
    meta_by_path: dict[str, dict] = {}
    if args.manifest:

        mrows = load_manifest(Path(args.manifest).expanduser())
        label_src = Path(args.labels).expanduser() if args.labels else None
        if label_src:
            for r in load_manifest(label_src):
                meta_by_path[r["path"]] = r
        kept, excluded, dirty = [], [], []
        for r in mrows:
            cache = Path(r.get("cache") or r["extra_cache"])
            if not cache.exists():
                excluded.append((Path(r["path"]), "cache-missing"))
                continue
            # No first pages (a blank start) or a file over today's size cap:
            # everything such a file contributes is added by the option.
            text = ""
            if r.get("cache") and not (r.get("full") and _over_cap(r)):
                text = cache.read_text(encoding="utf-8")
            if r.get("tier") in ("bulk",):
                text = text[:BULK_HEAD_CHARS]
            kept.append((Path(r["path"]), text))
            # Labels may come from a separate manifest, but provenance always
            # belongs to the exact cache read above.
            src = meta_by_path.setdefault(r["path"], r)
            if src is not r:
                for key in ("sha256", "ocr_pages", "ocr_revision", "full",
                            "extra_cache", "cache", "size", "kind", "tier"):
                    src[key] = r.get(key)
        t_scan = time.time() - t0
        print(f"manifest: {len(kept)} indexable files ({len(excluded)} cache-missing) "
              f"({t_scan:.1f}s)")
    else:
        kept, excluded, dirty = plan(roots)
        t_scan = time.time() - t0
        print(f"scan: {len(kept)} candidate files, {len(excluded)} skipped by path, "
              f"{len(dirty)} excluded by content sweep ({t_scan:.1f}s)")

    only: set[str] | None = None
    if args.only_paths:
        only = read_path_list(Path(args.only_paths).expanduser())
        kept = [(p, text) for p, text in kept if str(p) in only]
        print(f"only-paths: {len(only)} listed, {len(kept)} among the candidates, "
              f"{len(only) - len(kept)} not found")

    if args.dry_run:
        by_reason: dict[str, int] = {}
        for _, r in excluded:
            by_reason[r.split(":")[0]] = by_reason.get(r.split(":")[0], 0) + 1
        print("skip reasons:", json.dumps(by_reason, sort_keys=True))
        print("credential-sweep exclusions:")
        for p, rules in dirty:
            print(f"  {p}  [{rules}]")
        nchunks = 0
        for p, text in kept:
            title, row = p.stem.replace("-", " "), meta_by_path.get(str(p))
            head = sum(1 for _ in _chunks(text, title, row))
            nchunks += head + len(_extra_chunks(row, title, text, head))
        print(f"would embed ~{nchunks} chunks from {len(kept)} files")

        have: dict[str, str] = {}
        have_rows: dict[str, int] = {}
        if not args.rebuild and K.LANCE_DIR.exists():
            import lancedb

            db = lancedb.connect(str(K.LANCE_DIR))
            if K.TABLE in db.table_names():
                have, have_rows = load_have(db.open_table(K.TABLE))
        added, updated, gone = plan_changes(
            {str(p): (p, text) for p, text in kept}, have, meta_by_path, roots,
            prune=not args.manifest and only is None, only=only,
            keep=unread_paths(excluded))
        gone_rows = sum(have_rows.get(p, 0) for p in gone)
        _print_dry_run_plan(added, updated, gone, gone_rows,
                            sum(1 for p in have if not is_walk_row(p, roots)))
        refusal = prune_refusal(gone_rows, sum(have_rows.values()),
                                args.allow_large_prune)
        if refusal:
            print(f"a real run would refuse: {refusal}")
        if args.report:
            Path(args.report).write_text(
                json.dumps(
                    {
                        "kept": [str(p) for p, _ in kept],
                        "excluded": [[str(p), r] for p, r in excluded],
                        "dirty": [[str(p), r] for p, r in dirty],
                        "chunks_estimate": nchunks,
                    },
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
        return 0

    import lancedb

    emb = K.Embedder("ollama" if args.backend == "ollama" else
                     ("st" if args.backend == "st" else "auto"))
    print(f"embedder: {emb.backend} {emb.name} dim={emb.dim}")

    sub = index_substitution()

    def scrub(s: str) -> tuple[str, int]:
        return sub.scrub_text(s) if sub else (s, 0)

    def clean(s: str) -> str:
        return scrub(s)[0]

    K.LANCE_DIR.mkdir(parents=True, exist_ok=True)
    db = lancedb.connect(str(K.LANCE_DIR))
    if args.rebuild and K.TABLE in db.table_names():
        db.drop_table(K.TABLE)
    tbl = _table(db, emb.dim)
    if tbl.count_rows() and not args.allow_mixed_embedder:
        verify_embedder(tbl, emb)
    else:
        K.stamp_embedder(emb)
    if args.manifest:
        tbl, migrated = migrate_schema(db, tbl, emb.dim, meta_by_path,
                                       force=args.relabel, clean=clean,
                                       depth=any(r.get("full") for r in mrows))
        if migrated:
            print(f"schema migration: {migrated} existing rows carried over with "
                  "metadata columns (no re-embedding)")

    have, have_rows = load_have(tbl)

    kept_map = {str(p): (p, text) for p, text in kept}

    added, updated, gone = plan_changes(
        kept_map, have, meta_by_path, roots,
        prune=not args.manifest and only is None, only=only,
            keep=unread_paths(excluded))
    changed = added + updated

    gone_rows = sum(have_rows.get(p, 0) for p in gone)
    refusal = prune_refusal(gone_rows, sum(have_rows.values()), args.allow_large_prune)
    if refusal:
        raise SystemExit(f"refusing to prune {len(gone)} files: {refusal} "
                         "Nothing was deleted.")

    print(f"unchanged: {len(kept_map) - len(changed)}  changed/new: {len(changed)}  "
          f"stale rows to delete: {len(gone)}")

    had_extra = load_extra(tbl)

    for sp in gone:
        tbl.delete(f"path = {sql_str(sp)}")

    # An earlier scan may have stored what such a link points to. These rows
    # are not stale files, so the prune limit does not apply to them.
    if args.skipped:
        linked = outside_links(Path(args.skipped).expanduser()) & have.keys() - kept_map.keys()
        for sp in sorted(linked):
            tbl.delete(f"path = {sql_str(sp)}")
        if linked:
            print(f"removed {len(linked)} files that link out of the folder")

    # Rows the option added go once no folder that has it on holds the file.
    off: set[str] = set()
    if had_extra:
        folders = K.full_book_folders()
        off = {sp for sp in had_extra if not K.under_full_books(sp, folders)}
        for sp in sorted(off):
            tbl.delete(f"path = {sql_str(sp)} AND depth = 'extra'")
        if off:
            print(f"full books off: removed the added rows of {len(off)} files")
        if args.skipped:
            off |= outside_links(Path(args.skipped).expanduser()) & had_extra.keys()
    has_depth = "depth" in tbl.schema.names

    # Unchanged books that still lack their rest: only the rest is embedded.
    extend: set[str] = set()
    if has_depth:
        changing = {str(p) for p, _, _ in changed}
        for sp, (p, text) in kept_map.items():
            row = meta_by_path.get(sp)
            if (sp not in changing and only is None and row and row.get("full")
                    and (sp not in had_extra or sp in off)):
                extend.add(sp)
                changed.append((p, text, row["sha256"]))

    t_embed = 0.0
    rows_added = 0
    chunks_dropped = 0
    rows_substituted = 0

    pending: list[tuple[dict, str]] = []
    buffer: list[dict] = []
    embedded_per_file: dict[str, int] = {}
    expected_per_file: dict[str, int] = {}
    # Passages without an embedding, per file. None of such a file is stored, so
    # its hash stays unknown to the index and the next run reads it again.
    failed_per_file: dict[str, int] = {}

    FLUSH_ROWS = 750

    pool = ThreadPoolExecutor(max_workers=max(1, args.workers))

    def flush_embed(force: bool = False) -> None:

        nonlocal t_embed, pending, buffer
        need = args.batch * max(1, args.workers)
        while len(pending) >= need or (force and pending):
            group = pending[:need]
            pending = pending[need:]
            batches = [group[i : i + args.batch] for i in range(0, len(group), args.batch)]
            te = time.time()
            if len(batches) == 1:
                results = [emb.encode([t for _, t in batches[0]])]
            else:
                results = list(pool.map(lambda b: emb.encode([t for _, t in b]), batches))
            t_embed += time.time() - te
            for b, vecs in zip(batches, results):
                for (row, _), v in zip(b, vecs, strict=True):
                    if v is None:
                        failed_per_file[row["path"]] = failed_per_file.get(row["path"], 0) + 1
                        continue
                    row["vector"] = v
                    buffer.append(row)
                    embedded_per_file[row["path"]] = embedded_per_file.get(row["path"], 0) + 1
            if failed_per_file:
                buffer = [r for r in buffer if r["path"] not in failed_per_file]

    def flush_rows(force: bool = False) -> None:

        nonlocal rows_added, buffer
        if not buffer or not (force or len(buffer) >= FLUSH_ROWS):
            return
        done = {
            p
            for p, n in embedded_per_file.items()
            if n >= expected_per_file.get(p, 0)
        }
        ready = [r for r in buffer if r["path"] in done]
        if not ready:
            return
        tbl.add(ready)
        rows_added += len(ready)
        buffer = [r for r in buffer if r["path"] not in done]

    has_ocr_fields = "ocr_revision" in tbl.schema.names and "ocr_page" in tbl.schema.names
    for n, (p, text, sha) in enumerate(changed, 1):
        if str(p) in have and str(p) not in extend:
            tbl.delete(f"path = {sql_str(str(p))}")
        title = p.stem.replace("-", " ").replace("_", " ")
        mrow = meta_by_path.get(str(p))
        mtime = mrow["mtime"] if mrow else p.stat().st_mtime
        if mrow:
            root = mrow.get("root", "")
        else:
            root = "docs"
        meta = _meta(mrow, clean)
        if not meta["lang"]:
            meta["lang"] = K.detect_lang(text)
        n_file = 0
        head = list(_chunks(text, title, mrow))
        chunks = [] if str(p) in extend else [(c, None) for c in head]
        chunks += [(c, "extra") for c in _extra_chunks(mrow, title, text, len(head))]
        for c, depth in chunks:
            if has_depth:
                meta["depth"] = depth
            if has_ocr_fields:
                meta["ocr_page"] = c.meta.get("ocr_page")
                meta["ocr_revision"] = (mrow or {}).get("ocr_revision")
            if K.chunk_is_dirty(c.text):
                chunks_dropped += 1
                continue
            n_file += 1

            body, k_text = scrub(c.text)
            heading, k_head = scrub(c.heading_path)
            if k_text or k_head:
                rows_substituted += 1
            pending.append(
                (
                    {
                        "path": str(p),
                        "file_sha256": sha,
                        "mtime": mtime,
                        "chunk_idx": c.idx,
                        "heading_path": heading,
                        "text": body,
                        "kind": c.kind,
                        "cluster": "",
                        "start_line": c.start_line,
                        "root": root,
                        **meta,
                    },
                    body,
                )
            )
        expected_per_file[str(p)] = n_file
        flush_embed()
        flush_rows()
        if n % 50 == 0 or n == len(changed):
            print(f"  [{n}/{len(changed)}] {rows_added + len(buffer)} chunks, "
                  f"embed {t_embed:.0f}s", flush=True)
    flush_embed(force=True)
    flush_rows(force=True)
    pool.shutdown(wait=True)

    failures = sum(failed_per_file.values())
    if failures:
        print(f"{failures} passage{'s' * (failures != 1)} in {len(failed_per_file)} "
              f"file{'s' * (len(failed_per_file) != 1)} {'has' if failures == 1 else 'have'} "
              "no embedding. Nothing new was stored for:", file=sys.stderr)
        for sp in sorted(failed_per_file)[:20]:
            print(f"  {sp}", file=sys.stderr)
        if len(failed_per_file) > 20:
            print(f"  (+{len(failed_per_file) - 20} more)", file=sys.stderr)
        print("The next run tries these files again.", file=sys.stderr, flush=True)

    total = tbl.count_rows()

    print("building FTS index on text ...")
    tbl.create_fts_index(
        "text", replace=True, with_position=True, **K.fts_index_kwargs(),
    )

    if off:
        drop_extra_caches(tbl, {had_extra[sp] for sp in off})
        # Deleted text stays readable in old table versions until they are pruned.
        tbl.optimize(cleanup_older_than=timedelta(0), delete_unverified=True)

    ANN_MIN_ROWS = 500_000
    if total >= ANN_MIN_ROWS:
        try:
            tbl.create_index(metric="cosine", replace=True)
        except Exception as exc:
            print(f"  ANN index skipped: {exc}")
    else:
        try:
            tbl.drop_index("vector_idx")
            print("  dropped the approximate vector index (exact scan is better here)")
        except Exception:
            pass

    size_mb = sum(f.stat().st_size for f in K.LANCE_DIR.rglob("*") if f.is_file()) / 1048576
    print(
        json.dumps(
            {
                "source": "manifest" if args.manifest else "walk",
                "files_indexed": len(kept_map),
                "files_reembedded": len(changed) - len(failed_per_file) - sum(
                    not expected_per_file.get(sp) for sp in extend),
                "chunks_total": total,
                "chunks_added": rows_added,
                "chunks_dropped_dirty": chunks_dropped,
                "rows_substituted": rows_substituted,
                "files_excluded_content": len(dirty),
                "files_skipped_path": len(excluded),
                "embed_seconds": round(t_embed, 1),
                "embed_failures": failures,
                "files_not_embedded": len(failed_per_file),
                "wall_seconds": round(time.time() - t0, 1),
                "index_mb": round(size_mb, 1),
                "embedder": f"{emb.backend}:{emb.name}",
                "batch": args.batch,
                "workers": args.workers,
            },
            ensure_ascii=False,
        )
    )
    return 0

if __name__ == "__main__":
    raise SystemExit(main(_cli_args))
