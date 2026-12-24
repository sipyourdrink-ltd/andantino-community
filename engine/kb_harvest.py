#!/usr/bin/env python3
"""Andantino local document engine."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True,
                    choices=["walk", "extract", "dedup", "classify", "order",
                             "resensitize"])
    ap.add_argument("--in", dest="src", action="append",
                    help="input JSONL (walk output for extract; manifests for dedup)")
    ap.add_argument("--manifest-out", dest="dst",
                    help="output JSONL (candidates for walk, manifest otherwise)")
    ap.add_argument("--skip-out", help="walk: where to write the skip log")
    ap.add_argument("--root", action="append", help="override harvest roots")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--kb-root", help="absolute index directory (overrides KB_ROOT)")
    ap.add_argument("--full-books", choices=["on", "off"],
                    help="walk: index long EPUBs and PDFs under --root in full; "
                         "stored for the folder, omitted keeps the stored choice")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--apply", action="store_true",
                    help="resensitize: rewrite the manifest (default reports only)")
    return ap


if __name__ == "__main__":
    import kb_runtime

    _cli_args = kb_runtime.parse_cli_args(_parser())

import kb_common as K
import kb_ocr

HARVEST = K.KB_ROOT / "harvest"
CANDIDATES = HARVEST / "candidates.jsonl"
SKIPPED = HARVEST / "skipped.jsonl"
MANIFEST = HARVEST / "manifest.jsonl"
CACHE = HARVEST / "text"

def _root_label(path: Path) -> str:
    s = str(path)
    if s.startswith("/Volumes/"):
        return "external"

    try:
        rel = path.relative_to(K.HOME / "code")
    except ValueError:
        return "other"
    return rel.parts[0] if rel.parts else "code"

def _prefix_excluded(path: Path) -> str | None:
    for pref in K.HARVEST_EXCLUDE_PREFIXES:
        try:
            path.relative_to(pref)
        except ValueError:
            continue
        return f"forbidden-prefix:{pref.name}"
    if K.RESTRICTED_PATH_RE.search(str(path)):
        return "restricted-path"
    return None

DEP_MANIFEST_STEMS = {
    "requirements", "requirements-dev", "requirements-test", "requirements_dev",
    "constraints", "robots", "packages", "pyvenv", "package-lock", "yarn",
}

def _name_excluded(path: Path) -> str | None:
    if K.credential_name_reason(path):
        if os.environ.get("KB_INCLUDE_NAME_FLAGGED") != "1":
            return "name-flagged"
    if path.suffix.lower() == ".dmg":
        return "disk-image"

    if path.name.startswith("~$"):
        return "office-lock-file"
    if (path.suffix.lower() == ".txt"
            and path.stem.lower() in DEP_MANIFEST_STEMS):
        return "dep-manifest"
    return None

def _kind_of(path: Path) -> str:
    suf = path.suffix.lower()
    if suf in {".md", ".markdown"}:
        return "md"
    if suf in {".txt", ".rst", ".org", ".adoc"}:
        return "txt"
    if suf in K.PDF_SUFFIXES:
        return "pdf"
    if suf in K.HTML_SUFFIXES:
        return "html"
    if suf in K.OFFICE_SUFFIXES:
        return suf.lstrip(".")
    if not suf:
        return "noext"
    return "?"

CREDENTIAL_IN_URL = re.compile(r"^([a-z+]+://)[^/@\s]*@")

def scrub_remote(url: str) -> str:
    return CREDENTIAL_IN_URL.sub(r"\1<credential-stripped>@", url)

SOURCE_MIME = re.compile(
    r"text/x-(shellscript|script|python|perl|ruby|php|lua|tcl|awk|sed|"
    r"c|c\+\+|chdr|java|makefile|cmake|asm|objective-c|go|rust|haskell|"
    r"lisp|scheme|erlang|msdos-batch)", re.I)

class GitProbe:

    def __init__(self) -> None:
        self.repo_of: dict[str, str | None] = {}
        self.remote: dict[str, str] = {}
        self.tracked: dict[str, set[str]] = {}
        self.modified: dict[str, set[str]] = {}

    def _repo_root(self, d: Path) -> str | None:
        key = str(d)
        if key in self.repo_of:
            return self.repo_of[key]
        cur = d
        seen: list[str] = []
        root: str | None = None
        while True:
            seen.append(str(cur))
            if (cur / ".git").exists():
                root = str(cur)
                break
            if cur.parent == cur or str(cur) in (str(K.HOME), "/", "/Volumes"):
                break
            cur = cur.parent
        for s in seen:
            self.repo_of[s] = root
        return root

    def _load(self, root: str) -> None:
        if root in self.remote:
            return
        base = ["git", "--no-optional-locks", "-C", root]
        try:
            r = subprocess.run(base + ["config", "--get", "remote.origin.url"],
                               capture_output=True, timeout=30)
            self.remote[root] = scrub_remote(r.stdout.decode().strip())
        except Exception:
            self.remote[root] = ""
        try:
            r = subprocess.run(base + ["ls-files", "-z"], capture_output=True, timeout=180)
            self.tracked[root] = set(r.stdout.decode("utf-8", "replace").split("\0")) - {""}
        except Exception:
            self.tracked[root] = set()
        self.modified[root] = set()
        if not self._is_own(self.remote[root]):
            try:
                r = subprocess.run(base + ["diff-index", "--name-only", "-z", "HEAD"],
                                   capture_output=True, timeout=180)
                self.modified[root] = set(r.stdout.decode("utf-8", "replace").split("\0")) - {""}
            except Exception:
                pass

    @staticmethod
    def _is_own(remote: str) -> bool:
        return False

    def probe(self, path: Path) -> dict:
        root = self._repo_root(path.parent)
        if not root:
            return {"repo": "", "remote": "", "state": "no-repo", "own": True}
        self._load(root)
        rel = str(path)[len(root) + 1:]
        remote = self.remote[root]
        own = self._is_own(remote) or not remote
        if rel in self.tracked[root]:
            state = "modified" if rel in self.modified[root] else "tracked"
        else:
            state = "untracked"
        return {"repo": Path(root).name, "remote": remote, "state": state, "own": own}

GENERATED_SITE_DIRS = {
    "site": ("mkdocs.yml", "mkdocs.yaml"),
    "_site": ("_config.yml", "_config.yaml"),
    "public": ("hugo.toml", "hugo.yaml", "config.toml"),
    "book": ("book.toml",),
}

def generated_site(parent: Path, name: str) -> bool:

    markers = GENERATED_SITE_DIRS.get(name)
    return bool(markers) and any((parent / m).exists() for m in markers)

def phase_walk(roots: list[Path], out_dir: Path,
               cand_out: Path | None = None, skip_out: Path | None = None) -> dict:
    cand_out = cand_out or CANDIDATES
    skip_out = skip_out or SKIPPED
    out_dir.mkdir(parents=True, exist_ok=True)
    git = GitProbe()
    cands: list[dict] = []
    skips: list[dict] = []
    noext_pending: list[Path] = []
    t0 = time.time()
    full_folders = K.full_book_folders()

    def unreadable(exc: OSError) -> None:
        skips.append({"path": str(exc.filename),
                      "reason": f"unreadable-folder:{exc.__class__.__name__}"})

    for root in roots:
        if _prefix_excluded(root):
            skips.append({"path": str(root), "reason": "restricted-path"})
            continue
        if not root.exists():
            skips.append({"path": str(root), "reason": "root-missing"})
            continue
        boundary = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable, followlinks=False):
            d = Path(dirpath)
            keep = []
            for n in dirnames:
                if n in K.HARVEST_EXCLUDE_DIRS or K.HARVEST_EXCLUDE_DIR_RE.match(n):
                    continue
                if _prefix_excluded(d / n):
                    continue
                if generated_site(d, n):
                    skips.append({"path": str(d / n), "reason": "generated-site"})
                    continue
                keep.append(n)
            dirnames[:] = keep
            for fn in filenames:
                p = d / fn
                if "\n" in fn:
                    skips.append({"path": str(p), "reason": "newline-in-name"})
                    continue
                reason = _prefix_excluded(p) or _name_excluded(p)
                if reason:
                    skips.append({"path": str(p), "reason": reason})
                    continue
                kind = _kind_of(p)
                if kind == "?":
                    continue
                try:
                    # A linked file is read only if it ends inside the chosen folder.
                    if p.is_symlink() and not Path(os.path.realpath(p)).is_relative_to(boundary):
                        skips.append({"path": str(p), "reason": "symlink-outside-folder"})
                        continue
                    st = p.stat()
                except OSError as exc:
                    skips.append({"path": str(p), "reason": f"stat:{exc.__class__.__name__}"})
                    continue
                cap = K.MAX_PDF_BYTES if kind == "pdf" else K.MAX_TEXT_BYTES
                full = kind in ("epub", "pdf") and K.under_full_books(p, full_folders)
                if full and kind == "epub":
                    cap = K.MAX_FULL_EPUB_BYTES
                if st.st_size > cap:
                    skips.append({"path": str(p), "reason": "oversize", "size": st.st_size,
                                  "kind": kind})
                    continue
                if st.st_size == 0:
                    skips.append({"path": str(p), "reason": "empty", "kind": kind})
                    continue
                row = {
                    "path": str(p),
                    "root": _root_label(p),
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "kind": kind,
                    "detected_by": "suffix",
                    "git": git.probe(p),
                }
                if full:
                    row["full"] = True
                if kind == "noext":
                    noext_pending.append(p)
                cands.append(row)

    mimes: dict[str, str] = {}
    if noext_pending:
        listing = "\n".join(str(p) for p in noext_pending).encode()
        try:
            r = subprocess.run(["file", "--mime-type", "-f", "-"], input=listing,
                               capture_output=True, timeout=600)
            for line in r.stdout.decode("utf-8", "replace").splitlines():
                if ": " in line:
                    fp, mt = line.rsplit(": ", 1)
                    mimes[fp] = mt.strip()
        except Exception:
            pass

    final: list[dict] = []
    for row in cands:
        kind = row["kind"]
        if kind == "noext":
            name = Path(row["path"]).name.lower()
            if K.non_prose_name(name) or K.HEX_NAME.match(name):
                skips.append({"path": row["path"], "reason": f"noext-name:{name[:24]}"})
                continue
            mt = mimes.get(row["path"], "")
            if mt and not mt.startswith("text/") and mt != "inode/x-empty":
                skips.append({"path": row["path"], "reason": f"noext-mime:{mt}"})
                continue
            if SOURCE_MIME.match(mt):
                skips.append({"path": row["path"], "reason": f"noext-source:{mt}"})
                continue
            row["detected_by"] = f"mime:{mt or 'unknown'}"

        g = row["git"]
        if not g["own"] and g["state"] == "tracked":
            skips.append({"path": row["path"], "reason": "third-party-tracked",
                          "repo": g["repo"]})
            continue
        row["origin"] = "own" if g["own"] else "third-party"
        final.append(row)

    cand_out.parent.mkdir(parents=True, exist_ok=True)
    cand_out.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in final), encoding="utf-8")
    skip_out.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in skips), encoding="utf-8")
    return {"candidates": len(final), "skipped": len(skips), "seconds": round(time.time() - t0, 1)}

SENSITIVE_PATH_RE = re.compile(
    r"(^|/|[-_ ])(medical|health|здоров\w*|медицин\w*|family[-_]?case|семейн\w*|"
    r"passports?|паспорт\w*|tax|taxes|finances?|финанс\w*|bank|банк\w*|"
    r"salary|payslips?|invoices?|legal|юрид\w*|court|суд|therapy|терап\w*|"
    r"psych\w*|психо\w*|relationships?|отношени\w*|divorce|развод|"
    r"insurance|bituach|битуах|teudat|id[-_]card|_private|"
    r"mortgage|ипотек\w*|наследств\w*)([-_/. ]|$)",
    re.I,
)

SENSITIVE_CONTENT_RE = re.compile(
    r"(диагноз|анализы крови|результаты анализов|мед\.?\s?справк|"
    r"адвокат|исковое заявление|судебн|решение суда|court hearing|"
    r"teudat zehut|תעודת זהות|номер паспорта|passport no\.|"
    r"\bIBAN\b|номер карты|card number|налогов|tax return|"
    r"психотерап|therapist|антидепресс|"
    r"алимент|опек[аи]|custody|раздел имущества)",
    re.I,
)

PERSONAL_PATH_RE = re.compile(
    r"(^|/)(life|career|interviews?|eva|channel|jobhunt|resume|cv|personal)(/|$)", re.I)

PUBLIC_PATH_RE = re.compile(
    r"(^|/)(docs|documentation|website|landing|homepage|public|www)(/|$)", re.I)

EXPORT_PATH_RE = re.compile(
    r"(^|/|[-_])(export|exports|blobs?|dump|dumps|telegram|whatsapp|takeout|"
    r"backup|backups)([-_/.]|$)", re.I)

SENSITIVE_HEAD_CHARS = 2048
SENSITIVE_BODY_SIGNALS = 2

def _sensitivity(path: str, text: str) -> str:
    if SENSITIVE_PATH_RE.search(path):
        return "sensitive"
    if text:
        if SENSITIVE_CONTENT_RE.search(text[:SENSITIVE_HEAD_CHARS]):
            return "sensitive"
        distinct = {m.group(0).lower() for m in SENSITIVE_CONTENT_RE.finditer(text)}
        if len(distinct) >= SENSITIVE_BODY_SIGNALS:
            return "sensitive"
    if PERSONAL_PATH_RE.search(path):
        return "personal"
    if PUBLIC_PATH_RE.search(path):
        return "public"
    return "internal"

def _unpacked_issue(path: Path) -> str | None:
    """A large EPUB is admitted only if it opens and unpacks to a bounded size."""
    try:
        with zipfile.ZipFile(path) as book:
            size = sum(item.file_size for item in book.infolist())
    except (OSError, zipfile.BadZipFile):
        return "unreadable"
    return "oversize" if size > K.MAX_FULL_EPUB_UNPACKED else None

def _rest_of_pdf(path: Path, out: dict) -> str:
    """Pages 3 onward of a long PDF, or nothing if they may not be indexed."""
    text, note = K.extract_pdf(path, "full")
    if not text:
        out["full_issue"] = note
        return ""
    rest = "\f".join(text.split("\f")[2:])[: 8 * 1024 * 1024]
    if not rest.strip():
        return ""
    if K.file_verdict(rest)[0] == "exclude":
        out["full_issue"] = "credential-sweep"
        return ""
    return rest

def _one(row: dict) -> dict:
    p = Path(row["path"])
    kind = row["kind"]
    out = dict(row)
    try:
        sha = K.sha256_file(p)
    except OSError as exc:
        out.update(skip="hash-error:" + exc.__class__.__name__)
        return out
    out["sha256"] = sha
    tier = "full"
    if kind == "pdf":
        meta = K.pdf_meta(p)
        if not meta:
            out.update(skip="pdf-unreadable", tier="full")
            return out
        if meta.get("encrypted", "no").startswith("yes"):
            out.update(skip="pdf-encrypted", tier="full")
            return out
        tier = K.pdf_tier(meta, row["size"])
        out["pdf_pages"] = meta.get("pages", "")
        out["pdf_producer"] = (meta.get("producer") or meta.get("creator") or "")[:60]
        out["pdf_title"] = (meta.get("title") or "")[:120]
    out["tier"] = tier

    if row.get("full") and kind == "epub" and row["size"] > K.MAX_TEXT_BYTES:
        if issue := _unpacked_issue(p):
            out["skip"] = issue
            return out

    text, note = K.extract_any(p, kind, tier)
    ocr = {}
    if kind == "pdf":
        text, ocr = kb_ocr.enrich(p, text, note, out["pdf_pages"], tier, CACHE, sha)
        if ocr.get("ocr_issue"):
            out["ocr_issue"] = ocr["ocr_issue"]
        if ocr.get("ocr_pages"):
            note = "ocr" if note == "no-text-layer" else f"{note}+ocr"
    out["detected_by"] = f"{out['detected_by']}|{note}"
    rest = ""
    if row.get("full") and kind == "pdf" and tier == "library":
        rest = _rest_of_pdf(p, out)
    if not text.strip() and not rest:
        out["skip"] = ocr.get("ocr_issue") or (note if note != "read" else "empty-after-extract")
        return out
    if kind in ("noext", "html"):
        ok, why = K.looks_like_prose(text)
        if not ok:
            out["skip"] = f"not-prose:{why}"
            return out
    if len(text) > 8 * 1024 * 1024:
        text = text[: 8 * 1024 * 1024]
        out["truncated"] = True

    verdict, findings = K.file_verdict(text)
    out["sweep"] = [{"kind": f.kind, "rule": f.rule, "line": f.line_no} for f in findings]
    if verdict == "exclude":
        out["skip"] = "credential-sweep:" + ",".join(
            sorted({f.rule for f in findings if f.kind == "high"}))
        return out

    out["lang"] = K.detect_lang(text if text.strip() else rest)
    out["chars"] = len(text)
    out["sensitivity"] = _sensitivity(row["path"], text)
    if rest and _sensitivity(row["path"], rest) == "sensitive":
        out["sensitivity"] = "sensitive"
    if EXPORT_PATH_RE.search(row["path"]):
        out["origin"] = "export"
    if ocr.get("ocr_pages"):
        ocr["ocr_revision"] = kb_ocr.revision(text, ocr["ocr_pages"])
        dest = kb_ocr.store(CACHE, sha, tier, text, ocr)
        out.update(ocr)
    else:
        if ocr.get("ocr_unread"):
            out["ocr_unread"] = ocr["ocr_unread"]
        dest = None
        if text.strip():
            dest = CACHE / sha[:2] / f"{sha}.txt"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                dest.write_text(text, encoding="utf-8")
    if dest:
        out["cache"] = str(dest)
    # Written only now: a document the sweep excluded above leaves no text behind.
    if rest:
        extra = CACHE / sha[:2] / f"{sha}.extra.txt"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text(rest, encoding="utf-8")
        out["extra_cache"] = str(extra)

    if out["sensitivity"] != "sensitive":
        out["title"] = _first_title(text)
    return out

HEADING_LINE = re.compile(r"^#{1,6}\s+(.*\S)")

def _first_title(text: str) -> str:
    head = ""
    first = ""
    for line in text.splitlines()[:80]:
        s = line.strip()
        if not s or s.startswith(("---", "===", "|", "```", "<!--")):
            continue
        m = HEADING_LINE.match(s)
        if m and not head:
            head = m.group(1)
            continue
        if not first and len(s) > 12 and not s.startswith(("#", "*", "-", ">")):
            first = s
        if head and first:
            break
    return (head or first or "")[:180]

def _canon_rank(row: dict) -> tuple:
    r = row["root"]
    tier = 0 if r == "docs" else (2 if r == "external" else 1)
    return (tier, len(row["path"]), row["path"])

def phase_extract(jobs: int, src: Path | None = None, dst: Path | None = None) -> dict:
    src = src or CANDIDATES
    dst = dst or MANIFEST
    rows = [json.loads(l) for l in src.read_text(encoding="utf-8").splitlines() if l]
    CACHE.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    done: list[dict] = []
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        for n, res in enumerate(ex.map(_one, rows), 1):
            done.append(res)
            if n % 500 == 0:
                print(f"  [{n}/{len(rows)}] {time.time() - t0:.0f}s", flush=True)
    dst.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in done), encoding="utf-8")
    return {
        "rows": len(done),
        "extracted": sum(1 for r in done if not r.get("skip")),
        "skipped": sum(1 for r in done if r.get("skip")),
        "seconds": round(time.time() - t0, 1),
    }

def phase_dedup(sources: list[Path], dst: Path | None = None) -> dict:

    dst = dst or MANIFEST
    done: list[dict] = []
    for src in sources:
        done.extend(
            json.loads(l) for l in src.read_text(encoding="utf-8").splitlines() if l)

    by_sha: dict[str, list[dict]] = {}
    for r in done:
        if r.get("skip") or not r.get("sha256"):
            continue
        by_sha.setdefault(r["sha256"], []).append(r)
    dups = 0
    for _sha, group in by_sha.items():
        if len(group) == 1:
            continue
        group.sort(key=_canon_rank)
        canon = group[0]
        canon["also_at"] = [g["path"] for g in group[1:]]
        for g in group[1:]:
            g["dup_of"] = canon["path"]
            dups += 1

    dst.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in done), encoding="utf-8")
    kept = [r for r in done if not r.get("skip") and not r.get("dup_of")]
    return {
        "rows": len(done),
        "indexable": len(kept),
        "skipped": sum(1 for r in done if r.get("skip")),
        "duplicates": dups,
        "sensitive": sum(1 for r in kept if r.get("sensitivity") == "sensitive"),
    }

DOMAIN_RULES: list[tuple[str, str, str]] = [
    (r"/(?:docs|documentation)/", "documentation", "-"),
    (r"/(?:papers|research)/", "research", "-"),
]

DOMAIN_RULES_C = [(re.compile(p, re.I), d, pr) for p, d, pr in DOMAIN_RULES]

DOC_KIND_RULES: list[tuple[str, str]] = [
    (r"/runbooks?/|/playbooks?/|(^|/|[-_])runbook([-_/.]|$)", "runbook"),
    (r"/tickets?/|/backlog/|/issues?/|(^|/)p\d-\d+", "ticket"),
    (r"/(specs?|adr|adrs|design|rfcs?|proposals?)/|(^|[-_])(spec|adr|rfc|design)([-_/.]|$)", "spec"),
    (r"/(research|analysis|dossiers?)/|(^|[-_])(research|analysis)([-_/.]|$)", "research"),
    (r"/(calls?|transcripts?|meetings?)/|(^|[-_])(transcript|call|meeting|interview)([-_/.]|$)", "transcript"),
    (r"/(exports?|blobs?|dumps?|takeout)/", "export"),
    (r"(^|/)(readme|index|contributing|changelog)", "reference"),
]
DOC_KIND_RULES_C = [(re.compile(p, re.I), k) for p, k in DOC_KIND_RULES]

BULK_CHARS = 60_000

HEAVY_CHARS = 250_000
BULK_NAME_RE = re.compile(
    r"(gitlog|git[-_]log|changelog|ingest\d*|duplicates|stars?[-_]table|"
    r"playlist|dump|[-_.]log$|access[-_]log|history|snapshot)", re.I)

def _tier(row: dict, status: str = "") -> str:
    tier = row.get("tier", "full")
    if tier == "library":
        return tier
    chars = row.get("chars", 0)

    if row.get("kind") in ("epub", "fb2", "mobi"):
        return "bulk"
    if chars <= BULK_CHARS:
        return tier
    stem = Path(row["path"]).stem.lower()
    if row.get("origin") == "export" or BULK_NAME_RE.search(stem):
        return "bulk"
    if row.get("kind") in ("txt", "noext", "html") and chars > 150_000:
        return "bulk"
    if chars > HEAVY_CHARS and status in ("archive", "stale"):
        return "bulk"
    return tier

ARCHIVE_RE = re.compile(
    r"(^|/|[-_])(archive|archived|outdated|_inactive|inactive|deprecated|old|"
    r"rescue|from_ext_drives|closed|legacy|superseded)([-_/.]|$)", re.I)

TOPIC_STOP = set("""the a an and or of to in for on is are be with as by at from
все если или это как что для при над под уже ещё они там был была было были быть
есть нет так тоже чтобы который которая которые про без из до по на не ну да мы
вы он я ты его её их наш ваш свой один два три md txt pdf docx doc readme index
notes note new final draft copy v1 v2 2026 2025 2024 2023""".split())

WORD = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё_-]{2,}")

def _topic(row: dict) -> str:
    src = row.get("title") or ""
    if not src:
        src = Path(row["path"]).stem.replace("-", " ").replace("_", " ")
    words = [w for w in WORD.findall(src) if w.lower() not in TOPIC_STOP]
    return " ".join(words[:6])[:70] or Path(row["path"]).stem[:70]

def phase_classify(now: float, target: Path | None = None) -> dict:
    target = target or MANIFEST
    rows = [json.loads(l) for l in target.read_text(encoding="utf-8").splitlines() if l]
    counts: dict[str, int] = {}
    tiers: dict[str, int] = {}
    for r in rows:
        p = r["path"]
        domain, project = "unsorted", "-"
        for pat, d, pr in DOMAIN_RULES_C:
            if pat.search(p):
                domain, project = d, pr
                break
        r["domain"], r["project"] = domain, project
        kind = "note"
        for pat, k in DOC_KIND_RULES_C:
            if pat.search(p):
                kind = k
                break
        if r.get("tier") == "library":
            kind = "reference"
        elif r.get("sensitivity") == "sensitive":
            kind = "personal-record"
        elif r.get("origin") == "export":
            kind = "export"
        if ARCHIVE_RE.search(p):
            r["status"] = "archive"
        elif now - r.get("mtime", 0) < 90 * 86400:
            r["status"] = "active"
        else:
            r["status"] = "stale"

        r["tier"] = _tier(r, r["status"])
        if r["tier"] in ("library", "bulk"):
            kind = "reference"
        r["doc_kind"] = kind
        r["topic"] = _topic(r)
        if not r.get("skip") and not r.get("dup_of"):
            counts[domain] = counts.get(domain, 0) + 1
            tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
    target.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return {
        "rows": len(rows),
        "tiers": tiers,
        "domains": dict(sorted(counts.items(), key=lambda t: -t[1])),
    }

DEPRIORITISED_DOMAINS = {"reference", "archive-media"}
STATUS_RANK = {"active": 0, "stale": 1, "archive": 2}

def _band(r: dict) -> int:
    if r.get("domain") in ("reference",) or r.get("origin") == "third-party":
        return 2
    if r.get("tier") in ("library", "bulk") or r.get("origin") == "export" \
            or r.get("domain") in DEPRIORITISED_DOMAINS:
        return 1
    return 0

def phase_resensitize(target: Path | None = None, apply: bool = False) -> dict:

    target = target or MANIFEST
    rank = {"public": 0, "internal": 1, "personal": 2, "sensitive": 3}
    rows = [json.loads(l) for l in target.read_text(encoding="utf-8").splitlines() if l]
    changed, no_text = 0, 0
    by_change: dict[str, int] = {}
    for r in rows:
        was = r.get("sensitivity")
        cache = r.get("cache")
        if not was or not cache:
            continue
        try:
            text = Path(cache).read_text(encoding="utf-8", errors="replace")
        except OSError:
            no_text += 1
            continue
        now = _sensitivity(r["path"], text)
        if now == was or rank.get(now, 0) <= rank.get(was, 0):
            continue
        changed += 1
        by_change[f"{was}->{now}"] = by_change.get(f"{was}->{now}", 0) + 1
        if apply:
            r["sensitivity"] = now
    if apply and changed:
        tmp = target.with_suffix(target.suffix + ".resensitize")
        with tmp.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(target)
    return {"rows": len(rows), "changed": changed, "no_text": no_text,
            "by_change": by_change, "applied": bool(apply and changed)}

def phase_order(src: Path, dst: Path) -> dict:
    rows = [json.loads(l) for l in src.read_text(encoding="utf-8").splitlines() if l]
    live = [r for r in rows if not r.get("skip") and not r.get("dup_of")]
    bands: dict[int, dict[str, list[dict]]] = {0: {}, 1: {}, 2: {}}
    for r in live:
        bands[_band(r)].setdefault(r.get("domain", "unsorted"), []).append(r)
    out: list[dict] = []
    for b in (0, 1, 2):
        by_dom = bands[b]
        for lst in by_dom.values():
            lst.sort(key=lambda r: (STATUS_RANK.get(r.get("status"), 3), -r.get("mtime", 0)))

        order = sorted(by_dom, key=lambda d: -len(by_dom[d]))
        deepest = max((len(by_dom[d]) for d in order), default=0)
        for i in range(deepest):
            for d in order:
                if i < len(by_dom[d]):
                    out.append(by_dom[d][i])
    dst.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
    return {
        "ordered": len(out),
        "band_own": sum(1 for r in out if _band(r) == 0),
        "band_bulk_export": sum(1 for r in out if _band(r) == 1),
        "band_third_party": sum(1 for r in out if _band(r) == 2),
    }

def main(args: argparse.Namespace | None = None) -> int:
    if args is None:
        args = _parser().parse_args()

    dst = Path(args.dst).expanduser() if args.dst else None
    srcs = [Path(s).expanduser() for s in (args.src or [])]
    if args.phase == "walk":
        if not args.root:
            raise ValueError("Select a library folder first")
        roots = [Path(r).expanduser().resolve() for r in args.root]
        if args.full_books:
            for root in roots:
                K.set_full_books(root, args.full_books == "on")
        print(json.dumps(
            phase_walk(roots, args.out or HARVEST, dst,
                       Path(args.skip_out).expanduser() if args.skip_out else None),
            ensure_ascii=False))
    elif args.phase == "extract":
        print(json.dumps(phase_extract(args.jobs, srcs[0] if srcs else None, dst),
                         ensure_ascii=False))
    elif args.phase == "order":
        print(json.dumps(phase_order(srcs[0] if srcs else MANIFEST,
                                     dst or (HARVEST / "manifest.ordered.jsonl")),
                         ensure_ascii=False))
    elif args.phase == "resensitize":
        print(json.dumps(phase_resensitize(srcs[0] if srcs else None, args.apply),
                         ensure_ascii=False))
    elif args.phase == "dedup":
        print(json.dumps(phase_dedup(srcs or [MANIFEST], dst), ensure_ascii=False))
    else:
        print(json.dumps(phase_classify(time.time(), dst), ensure_ascii=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main(_cli_args))
