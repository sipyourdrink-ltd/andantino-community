"""One local folder scan's aggregate readiness and approved search identities."""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

OCR_ISSUES = {
    "ocr-helper-unavailable": "AndantinoOCR is missing or failed to process a scanned page.",
    "ocr-languages-unavailable": "Tesseract or its English, Russian and Hebrew data could not be used.",
}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_BOUNDS = ["eligible-files-only", "eligible-hidden-files-included", "last-completed-scan"]
_SKIP_REASONS = {
    "archive-read-failed", "credential-sweep", "docx-read-failed", "duplicate", "empty",
    "empty-after-extract", "hash-error", "no-text-layer", "not-prose", "oversize",
    "pdf-encrypted", "pdf-unreadable", "pdfkit-unavailable", "unreadable",
    *OCR_ISSUES,
}
_MAX_FILTER_BYTES = 256 * 1024
_MAX_FILTER_FILES = 1500


@dataclass(frozen=True)
class Candidate:
    sha: str | None
    skip: str | None
    incomplete_ocr: bool = False
    ocr_issue: str | None = None


@dataclass(frozen=True)
class Snapshot:
    payload: dict
    salt: bytes
    files: dict[str, str | None]
    approved: frozenset[str]
    # Empty string means the approved scope contains no searchable sources.
    # None means a safe predicate could not be assembled.
    where: str | None


def unknown(folder: str | None, reason: str, checked_at: str | None = None) -> dict:
    return {"folder": folder, "checked_at": checked_at, "ready": None, "total": None,
            "new": None, "changed": None, "removed": None, "skipped": [],
            "scope_notes": [reason]}


def _digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _token(salt: bytes, label: bytes, value: str) -> str:
    return hmac.digest(salt, label + b"\0" + os.fsencode(value), "sha256").hex()


def _tokens(salt: bytes, files: dict[str, Candidate]) -> dict[str, str | None]:
    return {_token(salt, b"path", path): _token(salt, b"sha", row.sha) if row.sha else None
            for path, row in files.items()}


def _rows(path: Path):
    with path.open(encoding="utf-8") as rows:
        for line in rows:
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("path"), str):
                    raise ValueError("untrustworthy harvest row")
                yield row


def _skip(value: str) -> str:
    # Report a known reason only, never a detector's content or file name.
    base = value.partition(":")[0]
    return base if base in _SKIP_REASONS else "unavailable"


def observed_files(kb_root: Path, folder: Path) -> dict[str, Candidate]:
    """Accept only a completed harvest's eligible rows within its named scope.

    The walker silently omits unsupported suffixes and excluded directories.
    Early skips with a known eligible kind and no body still count as files.
    """
    if not folder.is_dir() or not os.access(folder, os.R_OK | os.X_OK):
        raise OSError("selected folder cannot be inspected")
    harvest = kb_root / "harvest"
    files: dict[str, Candidate] = {}

    def add(row: dict, skip: str | None) -> None:
        path = Path(row["path"])
        if not path.is_relative_to(folder):
            raise ValueError("harvest belongs to a different folder")
        if not path.resolve().is_relative_to(folder):
            return  # A symlink can name content beyond the approved folder.
        sha = row.get("sha256")
        if str(path) in files or (skip is None and not _digest(sha)):
            raise ValueError("untrustworthy harvest identity")
        issue = row.get("ocr_issue")
        files[str(path)] = Candidate(
            sha if _digest(sha) else None, skip, bool(row.get("ocr_unread")),
            issue if isinstance(issue, str) and issue in OCR_ISSUES else None,
        )

    for row in _rows(harvest / "manifest.jsonl"):
        reason = row.get("skip")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("untrustworthy harvest status")
        add(row, _skip(reason) if reason else ("duplicate" if row.get("dup_of") else None))
    for row in _rows(harvest / "skipped.jsonl"):
        if row.get("reason") == "root-missing":
            raise OSError("selected folder could not be inspected")
        if row.get("kind") not in (None, "?", "noext") and row.get("reason") in ("empty", "oversize"):
            add(row, row["reason"])
    return files


def _predicate(files: dict[str, Candidate], salt: bytes, approved: frozenset[str]) -> str | None:
    if not approved:
        return ""
    if len(approved) > _MAX_FILTER_FILES:
        return None
    literals = []
    for path, row in files.items():
        if row.sha and _token(salt, b"path", path) in approved:
            # The last 64 characters are always the SHA-256, so concatenation
            # uniquely identifies (path, fingerprint) without a SQL wildcard.
            literals.append("'" + (path + row.sha).replace("'", "''") + "'")
    if len(literals) != len(approved):
        return None
    where = "concat(path, file_sha256) IN (" + ", ".join(literals) + ")"
    return where if len(os.fsencode(where)) <= _MAX_FILTER_BYTES else None


def complete(folder: Path, files: dict[str, Candidate], indexed: set[str],
             previous: Snapshot | None) -> Snapshot:
    salt = previous.salt if previous else secrets.token_bytes(32)
    signatures = _tokens(salt, files)
    approved = frozenset(_token(salt, b"path", p) for p in indexed)
    skipped = Counter(r.skip or "not-indexed" for p, r in files.items() if p not in indexed)
    new = changed = removed = None
    scope_notes = _BOUNDS.copy()
    if previous and previous.payload["folder"] == str(folder):
        before = previous.files
        common = signatures.keys() & before.keys()
        new = len(signatures.keys() - before.keys())
        removed = len(before.keys() - signatures.keys())
        if all(signatures[key] is not None and before[key] is not None for key in common):
            changed = sum(signatures[key] != before[key] for key in common)
        else:
            scope_notes.append("comparison-incomplete")
    else:
        scope_notes.append("no-prior-scan")
    if skipped["no-text-layer"]:
        scope_notes.append("no-readable-text")
    if any(files[path].incomplete_ocr for path in indexed if path in files):
        scope_notes.append("partial-ocr")
    scope_notes.extend(sorted({row.ocr_issue for row in files.values() if row.ocr_issue}))
    if not files:
        scope_notes.append("no-eligible-files")
    payload = {
        "folder": str(folder),
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "ready": len(approved), "total": len(files),
        "new": new, "changed": changed, "removed": removed,
        "skipped": [{"reason": reason, "count": count} for reason, count in sorted(skipped.items()) if count],
        "scope_notes": scope_notes,
    }
    where = _predicate(files, salt, approved)
    if where is None:
        payload["scope_notes"].append("scope-too-large")
    return Snapshot(payload, salt, signatures, approved, where)


def save(kb_root: Path, snapshot: Snapshot) -> None:
    """Publish only completed aggregate data and opaque profile-local tokens."""
    target = kb_root / "library-readiness.json"
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=kb_root, mode="w", encoding="utf-8", delete=False) as f:
            staged = Path(f.name)
            json.dump({"version": 1, "payload": snapshot.payload,
                       "salt": snapshot.salt.hex(), "files": snapshot.files,
                       "approved": sorted(snapshot.approved)}, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        staged.replace(target)
    finally:
        if staged:
            staged.unlink(missing_ok=True)


def load(kb_root: Path) -> Snapshot | None:
    try:
        stored = json.loads((kb_root / "library-readiness.json").read_text(encoding="utf-8"))
        if stored["version"] != 1 or not _digest(stored["salt"]):
            return None
        payload = stored["payload"]
        folder = Path(payload["folder"])
        fingerprints = stored["files"]
        approved = frozenset(stored["approved"])
        if (not folder.is_absolute() or not isinstance(payload["checked_at"], str)
                or not isinstance(payload["scope_notes"], list)
                or not all(isinstance(note, str) for note in payload["scope_notes"])
                or not isinstance(payload["skipped"], list)
                or payload["total"] != len(fingerprints) or payload["ready"] != len(approved)
                or not approved.issubset(fingerprints)
                or any(fingerprints[token] is None for token in approved)
                or any(not _digest(k) or (v is not None and not _digest(v))
                       for k, v in fingerprints.items())):
            return None
        salt = bytes.fromhex(stored["salt"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    # A crash or interrupted indexing may have changed the manifest before
    # committing its successor snapshot. Keep the aggregate but block search.
    try:
        files = observed_files(kb_root, folder)
        where = _predicate(files, salt, approved) if _tokens(salt, files) == fingerprints else None
    except (OSError, ValueError, RuntimeError):
        where = None
    return Snapshot(payload, salt, fingerprints, approved, where)
