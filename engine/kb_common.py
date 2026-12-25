"""Andantino local document engine."""

from __future__ import annotations

import kb_runtime

import hashlib
import json
import math
import os
import re
import shutil
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

def fts_index_kwargs() -> dict:

    lang = os.environ.get("KB_FTS_LANG", "").strip()
    if not lang:
        return {"base_tokenizer": "simple"}
    if lang == "ru":
        return {
            "base_tokenizer": "simple",
            "language": "Russian",
            "stem": True,
            "remove_stop_words": False,
            "lower_case": True,
            "ascii_folding": True,
        }
    raise SystemExit(
        f"KB_FTS_LANG={lang!r}: allowed values are empty (simple) or 'ru'"
    )

HOME = Path.home()
DOCS = HOME / "code" / "docs"
INFRA = HOME / "code" / "infra"

KB_ROOT_DEFAULT = DOCS / ".kb"
if not os.environ.get("KB_ROOT") or not Path(os.environ["KB_ROOT"]).is_absolute():
    raise ValueError("An absolute, explicit index directory is required")
KB_ROOT = Path(os.environ["KB_ROOT"]).absolute()

LANCE_DIR = KB_ROOT / "lance"

TABLE = os.environ.get("KB_TABLE", "chunks")
if not re.fullmatch(r"[A-Za-z0-9_]+", TABLE):
    raise SystemExit(f"KB_TABLE={TABLE!r}: letters, digits and _ only")

def read_jsonl(path: Path) -> list[dict]:

    rows: list[dict] = []
    with Path(path).expanduser().open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows

CORPUS_ROOTS = []

TEXT_SUFFIXES = {".md", ".txt", ".markdown"}

EXCLUDE_DIR_NAMES = {
    ".git",
    ".venv",
    ".venv-kb",
    "node_modules",
    "__pycache__",
    ".kb",

    ".secrets",
    "#recycle",
    "credentials",
    "_private",
    "passports",
    "corporate",
    ".pytest_cache",
    "site-packages",
}

EXCLUDE_PREFIXES = [HOME / "code" / "clients", DOCS / "career", DOCS / "blobs"]

EXCLUDE_NAME_RE = re.compile(
    r"(^\.env($|[.\-_])|\.env$|\.env\.[a-z]+$|"
    r"\.(key|pem|p12|pfx|jks|keystore|crt|cer|ppk)$|"
    r"(^|[._-])(credentials?|passport|secret|secrets)([._-]|$))",
    re.I,
)

EXCLUDE_PATH_WORDS = ("credentials", "_private", "passports", "corporate")

TOKEN_NAME_RE = re.compile(r"(^|[._-])tokens?([._-]|$)", re.I)
PROSE_DOC_SUFFIXES = {
    ".md", ".markdown", ".rst", ".org", ".adoc", ".html", ".htm", ".pdf",
    ".docx", ".doc", ".rtf", ".odt", ".pages", ".epub",
}

SECRETS_DIR_RE = re.compile(r"^\.secrets", re.I)

def credential_dir_reason(dirname: str) -> str | None:

    if SECRETS_DIR_RE.match(dirname):
        return f"dir:{dirname[:40]}"
    return None

def credential_name_reason(path: Path) -> str | None:

    name = path.name
    if EXCLUDE_NAME_RE.search(name):
        return f"name:{name[:40]}"
    if TOKEN_NAME_RE.search(name) and path.suffix.lower() not in PROSE_DOC_SUFFIXES:
        return f"name:{name[:40]}"
    return None

TOKEN_SHAPES: list[tuple[str, re.Pattern[str]]] = [
    ("github-pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("github-fine", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,}\b")),

    ("openai", re.compile(r"\bsk-(proj-|svcacct-)?[A-Za-z0-9]{32,}\b")),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{24,}\b")),
    ("openrouter", re.compile(r"\bsk-or-v1-[A-Za-z0-9]{32,}\b")),

    ("omniroute", re.compile(r"\bsk-[0-9a-f]{16}-[0-9a-f]{6}-[0-9a-f]{8}\b")),
    ("aws-akid", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack", re.compile(r"\bxox[abposr]-[0-9A-Za-z-]{10,}\b")),
    ("google-api", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("pypi", re.compile(r"\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}\b")),
    ("npm", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),

    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("ssh-key-body", re.compile(r"\bssh-(rsa|ed25519) AAAA[0-9A-Za-z+/=]{60,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("pg-dsn", re.compile(r"\b(postgres(ql)?|mysql|mongodb(\+srv)?|redis|amqp)://[^\s:@/]+:[^\s:@/]{6,}@")),
    ("infisical-st", re.compile(r"\bst\.[0-9a-f-]{30,}\.[0-9a-f]{30,}\b")),
    ("telegram-bot", re.compile(r"\b\d{9,12}:AA[A-Za-z0-9_-]{30,}\b")),
    ("stripe", re.compile(r"\b(sk|rk)_(live|test)_[A-Za-z0-9]{20,}\b")),
    ("resend", re.compile(r"\bre_[A-Za-z0-9]{24,}\b")),
]

SECRETISH = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|APIKEY|API_KEY|_KEY|PRIVATE|CREDENTIAL|"
    r"AUTH|SESSION|SALT|DSN|WEBHOOK|CONNECTION_STRING|ACCESS_ID|CLIENT_SECRET|"
    r"BEARER|SIGNING|ENCRYPT|CERT|PASSPHRASE|"
    r"(^|_)PASS($|_)|(^|_)PW($|_)|(^|_)PAT($|_)|RECOVERY_CODE|MNEMONIC|"
    r"SEED_PHRASE|SERVICE_ROLE)",
    re.I,
)

ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+|[-*]\s+)?([A-Za-z_][A-Za-z0-9_]{2,})\s*[:=]\s*(\S.*)$"
)

PLACEHOLDER = re.compile(
    r"^(|-|x+|changeme|your[-_ ].*|<.*>|\$\{.*\}|\.\.\.|todo|none|null|"
    r"replace[-_ ]?me|example.*|test|dummy|placeholder|__.*__|"
    r"sk-xxx.*|xxx+|секрет|password|redacted|\*+|`?sha256\(.*|nope|n/?a)$",
    re.I,
)

SHA12_HINT = re.compile(r"sha(256)?\s*\d{0,3}\s*[:=(]|sha12|\[:12\]", re.I)

def _entropy_ok(value: str) -> bool:

    v = value.strip().strip("`'\"")
    if len(v) < 20 or len(v) > 400:
        return False
    if any(c.isspace() for c in v):
        return False
    if PLACEHOLDER.match(v) or DECOY.search(v):
        return False
    if v.startswith(("/", "~", "./", "../", "http://", "https://")) and "@" not in v:
        return False
    classes = sum(
        [
            any(c.islower() for c in v),
            any(c.isupper() for c in v),
            any(c.isdigit() for c in v),
            any(not c.isalnum() for c in v),
        ]
    )
    return classes >= 3

DECOY = re.compile(
    r"(xxx|\$\{|\$\(|<[a-z_ ]{3,}>|\.\.\.|your[-_]|example|changeme|redact|"
    r"placeholder|dummy|sample|foo|bar|token_here|abc123|0000|1234567890)",
    re.I,
)

DSN_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://([^\s:@/]+):([^\s:@/]{6,})@"
)

def _match_is_real(rule: str, value: str) -> bool:

    if DECOY.search(value):
        return False
    if rule == "pg-dsn":
        m = DSN_RE.search(value)
        if not m:
            return False
        user, pw = m.group(1), m.group(2)
        if len(pw) < 12 or user.lower() in pw.lower() or pw.lower() in user.lower():
            return False
        classes = sum(
            [
                any(c.islower() for c in pw),
                any(c.isupper() for c in pw),
                any(c.isdigit() for c in pw),
                any(not c.isalnum() for c in pw),
            ]
        )
        return classes >= 3
    return True

@dataclass
class Finding:
    kind: str
    rule: str
    line_no: int

def sweep_text(text: str) -> list[Finding]:

    out: list[Finding] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if len(line) > 8000:
            line = line[:8000]
        for rule, pat in TOKEN_SHAPES:
            m = pat.search(line)
            if m and _match_is_real(rule, m.group(0)):
                out.append(Finding("high", rule, line_no))
        m = ASSIGNMENT.match(line)
        if m:
            name, value = m.group(1), m.group(2)
            if SECRETISH.search(name) and not SHA12_HINT.search(line) and _entropy_ok(value):
                out.append(Finding("med", f"assignment:{name[:24]}", line_no))
    return out

CREDENTIAL_PAIR_LINE = re.compile(
    r"^\s*[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\s*[:;|\t]\s*\S{4,}\s*$"
)

REMOTE_TARGET_AFTER_COLON = re.compile(
    r"^(?:[~/.]|[A-Za-z0-9._\-]+/)|\.git$|^[0-9]{2,5}$"
)

def _is_credential_pair(line: str) -> bool:
    m = CREDENTIAL_PAIR_LINE.match(line)
    if not m or DECOY.search(line):
        return False
    tail = line.split(":", 1)[-1] if ":" in line else re.split(r"[;|\t]", line, 1)[-1]
    tail = tail.strip()
    return not REMOTE_TARGET_AFTER_COLON.search(tail)

def _credential_list_lines(text: str) -> tuple[int, int, list[int]]:

    pairs = 0
    nonempty = 0
    where: list[int] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        nonempty += 1
        if len(line) > 8000:
            line = line[:8000]
        if _is_credential_pair(line):
            pairs += 1
            where.append(line_no)
    return pairs, nonempty, where

def credential_list_hit(text: str) -> tuple[int | None, list[int]]:

    pairs, nonempty, where = _credential_list_lines(text)
    if pairs >= 5 or (pairs >= 3 and nonempty and pairs / nonempty >= 0.3):
        return (where[0] if where else 0), where
    return None, where

def file_verdict(text: str) -> tuple[str, list[Finding]]:

    findings = sweep_text(text)
    if any(f.kind == "high" for f in findings):
        return "exclude", findings
    line, where = credential_list_hit(text)
    if line is not None:
        return "exclude", findings + [Finding("high", "credential-list", line)]
    findings = findings + [Finding("med", "credential-pair", n) for n in where]
    return "keep", findings

NAME_VALUE_LINE = re.compile(
    r"^\s*(?:export\s+|[-*]\s+)?([A-Za-z_][A-Za-z0-9_.:\-]{2,})\s*[:=]\s*(\S*)\s*$"
)

KEY_LIKE_VALUE = re.compile(r"^[A-Za-z0-9_\-.+]{32,}$")

def _looks_like_a_key(value: str) -> bool:
    return bool(
        KEY_LIKE_VALUE.match(value)
        and any(c.isdigit() for c in value)
        and any(c.isalpha() for c in value)
        and not PLACEHOLDER.match(value)
        and _entropy_ok(value)
    )

def is_credential_inventory(text: str) -> bool:

    pairs = keyish = nonblank = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        nonblank += 1
        m = NAME_VALUE_LINE.match(line)
        if not m:
            continue
        pairs += 1
        if _looks_like_a_key(m.group(2)):
            keyish += 1
    return nonblank >= 10 and keyish >= 3 and pairs >= 0.9 * nonblank

def chunk_is_dirty(text: str) -> bool:

    return bool(sweep_text(text)) or is_credential_inventory(text)

def path_excluded(path: Path) -> str | None:

    p = path.resolve()
    if RESTRICTED_PATH_RE.search(str(p)):
        return "restricted-path"
    for pref in EXCLUDE_PREFIXES:
        try:
            p.relative_to(pref)
        except ValueError:
            continue
        return f"prefix:{pref}"
    parts = p.parts
    for name in parts:
        if name in EXCLUDE_DIR_NAMES:
            return f"dir:{name}"
        if (reason := credential_dir_reason(name)):
            return reason
    low = str(p).lower()
    for word in EXCLUDE_PATH_WORDS:
        if f"/{word}/" in low or low.endswith(f"/{word}"):
            return f"path-word:{word}"
    if credential_name_reason(p):

        if os.environ.get("KB_INCLUDE_NAME_FLAGGED") != "1":
            return f"name:{p.name[:40]}"
    if p.suffix.lower() not in TEXT_SUFFIXES:
        return f"suffix:{p.suffix or '(none)'}"
    return None

def iter_corpus(roots: list[Path] | None = None, max_bytes: int = 4 * 1024 * 1024):

    for root in roots or CORPUS_ROOTS:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            d = Path(dirpath)
            dirnames[:] = [
                n
                for n in dirnames
                if n not in EXCLUDE_DIR_NAMES
                and not credential_dir_reason(n)
                and n.lower() not in EXCLUDE_PATH_WORDS
                and path_excluded(d / n / "_") != f"prefix:{d / n}"
            ]
            dirnames[:] = [
                n for n in dirnames if not any(str((d / n).resolve()) == str(p) for p in EXCLUDE_PREFIXES)
            ]
            for fn in sorted(filenames):
                p = d / fn
                if p.suffix.lower() not in TEXT_SUFFIXES:
                    continue
                reason = path_excluded(p)
                if reason:
                    yield p, reason
                    continue
                try:
                    if p.stat().st_size > max_bytes:
                        yield p, f"too-big:{p.stat().st_size}"
                        continue
                except OSError as exc:
                    yield p, f"stat-error:{exc.__class__.__name__}"
                    continue
                yield p, None

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()

HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")

TARGET_CHARS = 1900
OVERLAP_CHARS = 190
MIN_CHARS = 60

MAX_CHARS = 2 * TARGET_CHARS

SENTENCE_END = re.compile(r"(?<=[.!?;:…])\s+|\n")

@dataclass
class Chunk:
    heading_path: str
    text: str
    idx: int = 0
    start_line: int = 1
    kind: str = "prose"
    meta: dict = field(default_factory=dict)

def _split_long(body: str, start_line: int) -> list[tuple[str, int]]:

    lines = body.split("\n")
    out: list[tuple[str, int]] = []
    buf: list[str] = []
    buf_start = start_line
    size = 0
    in_fence = False
    for i, line in enumerate(lines):
        if FENCE.match(line):
            in_fence = not in_fence
        buf.append(line)
        size += len(line) + 1
        boundary = (not in_fence) and (line.strip() == "")
        if size >= TARGET_CHARS and boundary:
            out.append(("\n".join(buf).strip(), buf_start))

            tail: list[str] = []
            tail_len = 0
            for prev in reversed(buf[:-1] if len(buf) > 1 else []):
                if tail_len + len(prev) + 1 > OVERLAP_CHARS or len(tail) >= len(buf) - 1:
                    break
                tail.insert(0, prev)
                tail_len += len(prev) + 1
            buf = list(tail)
            buf_start = start_line + max(0, i - len(tail) + 1)
            size = tail_len
    rest = "\n".join(buf).strip()
    if rest:
        out.append((rest, buf_start))
    capped: list[tuple[str, int]] = []
    for t, ln in out:
        if t:
            capped.extend((piece, ln) for piece in _hard_wrap(t))
    return capped

def _hard_wrap(text: str) -> list[str]:

    if len(text) <= MAX_CHARS:
        return [text]
    pieces: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        end = min(pos + TARGET_CHARS, n)
        if end < n:
            window = text[pos:end]
            cuts = [m.end() for m in SENTENCE_END.finditer(window)]
            good = [c for c in cuts if c > TARGET_CHARS * 0.5]
            if good:
                end = pos + good[-1]
        pieces.append(text[pos:end].strip())
        if end >= n:
            break
        pos = max(end - OVERLAP_CHARS, pos + 1)
    return [p for p in pieces if p]

def chunk_markdown(text: str, *, title: str = "", min_chars: int = MIN_CHARS) -> list[Chunk]:

    lines = text.split("\n")
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, list[str], int]] = []
    cur: list[str] = []
    cur_path = title or ""
    cur_start = 1
    in_fence = False

    for i, line in enumerate(lines, 1):
        if FENCE.match(line):
            in_fence = not in_fence
        m = None if in_fence else HEADING.match(line)
        if m:
            if any(s.strip() for s in cur):
                sections.append((cur_path, cur, cur_start))
            level, name = len(m.group(1)), m.group(2)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, name))
            parts = ([title] if title else []) + [n for _, n in stack]
            cur_path = " > ".join(parts)
            cur = []
            cur_start = i
        else:
            cur.append(line)
    if any(s.strip() for s in cur):
        sections.append((cur_path, cur, cur_start))

    chunks: list[Chunk] = []
    for path, body_lines, start in sections:
        body = "\n".join(body_lines).strip()
        if len(body) < min_chars and chunks:

            leaf = path.rsplit(" > ", 1)[-1] if path else ""
            chunks[-1].text += f"\n\n{leaf}\n{body}"
            continue
        if not body:
            continue
        for piece, line_no in _split_long(body, start):
            head = f"{path}\n\n" if path else ""
            chunks.append(
                Chunk(
                    heading_path=path,
                    text=head + piece,
                    start_line=line_no,
                    kind="code" if piece.lstrip().startswith(("```", "~~~")) else "prose",
                )
            )
    for n, c in enumerate(chunks):
        c.idx = n
    return chunks

OLLAMA_URL = os.environ.get("KB_OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("KB_EMBED_MODEL", "qwen3-embedding:0.6b")
EMBED_DIM = int(os.environ.get("KB_EMBED_DIM", "1024"))

EMBEDDER_STAMP = KB_ROOT / ("embedder.json" if TABLE == "chunks"
                            else f"embedder.{TABLE}.json")

def stamp_embedder(emb: "Embedder") -> None:

    EMBEDDER_STAMP.parent.mkdir(parents=True, exist_ok=True)
    EMBEDDER_STAMP.write_text(
        json.dumps({"backend": emb.backend, "model": emb.name, "dim": emb.dim},
                   indent=1),
        encoding="utf-8")

def query_embedder() -> "Embedder":

    try:
        want = json.loads(EMBEDDER_STAMP.read_text(encoding="utf-8"))
    except Exception:
        return Embedder()
    emb = Embedder(want["backend"])
    if emb.name != want["model"] or emb.dim != want["dim"]:
        raise SystemExit(
            f"embedder mismatch: table was built with {want['backend']}:"
            f"{want['model']} dim={want['dim']}, this process got "
            f"{emb.backend}:{emb.name} dim={emb.dim}. Querying with a different "
            f"model returns confident nonsense. Fix the environment "
            f"(KB_EMBED_MODEL / ollama on 127.0.0.1:11434) and re-run."
        )
    return emb

def hf_offline() -> bool:
    """Honor either offline flag before Hugging Face initializes its HTTP client."""
    return any(os.environ.get(key, "").strip().upper() in {"1", "ON", "YES", "TRUE"}
               for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"))


class EmbeddingError(RuntimeError):
    """A question that has no embedding, so nothing can be ranked against it."""


class Embedder:

    def __init__(self, backend: str = "auto"):
        self.backend = backend
        self.name = ""
        self._st = None
        self.failed = 0
        self.ok = 0
        self.down = 0
        if backend in ("auto", "ollama") and self._ollama_ready():
            self.backend = "ollama"
            self.name = OLLAMA_MODEL
            self.dim = EMBED_DIM
            return
        if backend == "ollama":
            raise RuntimeError("ollama not reachable on 127.0.0.1:11434")
        from sentence_transformers import SentenceTransformer
        import torch

        self.backend = "sentence-transformers"
        self.name = os.environ.get("KB_ST_MODEL", "BAAI/bge-m3")
        device = "mps" if torch.backends.mps.is_available() else "cpu"
        self._st = SentenceTransformer(self.name, device=device,
                                       local_files_only=device == "cpu" or hf_offline())
        self.dim = self._st.get_sentence_embedding_dimension()

    @staticmethod
    def _ollama_ready() -> bool:
        try:
            with urllib.request.urlopen(f"{OLLAMA_URL}/api/version", timeout=3) as r:
                return r.status == 200
        except Exception:
            return False

    def _ollama_batch(self, texts: list[str], timeout: int = 600) -> list[list[float]]:
        payload = json.dumps({"model": self.name, "input": texts}).encode()
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())["embeddings"]

    def _runner_vectors(self, texts: list[str], timeout: int = 600) -> list[list[float]]:
        vecs = self._ollama_batch(texts, timeout)
        if len(vecs) != len(texts):
            raise ValueError(f"{len(vecs)} embeddings for {len(texts)} texts")
        for v in vecs:
            if len(v) != self.dim or not any(v) or not all(map(math.isfinite, v)):
                raise ValueError(f"an embedding is not {self.dim} usable numbers")
        return vecs

    def _runner_works(self) -> bool:
        """Whether a plain text still gets a vector, so a failure is the passage's own."""
        try:
            self._runner_vectors(["The orchard gate is open."], timeout=60)
        except Exception:
            return False
        return True

    QUERY_TASK = "Given a search query, retrieve relevant passages that answer the query"

    def _as_query(self, text: str) -> str:

        if "qwen3-embedding" not in self.name.lower():
            return text
        return f"Instruct: {self.QUERY_TASK}\nQuery: {text}"

    def encode(self, texts: list[str], kind: str = "document") -> list[list[float] | None]:
        """One vector per text. A passage that cannot be embedded gets None, so the
        caller can leave its file out; a question raises EmbeddingError. A vector of
        zeros would be stored, or searched with, as if it meant something."""
        if kind == "query":
            texts = [self._as_query(t) for t in texts]
        if self.backend != "ollama":
            vecs = self._st.encode(texts, normalize_embeddings=True, batch_size=8)
            return [list(map(float, v)) for v in vecs]
        if kind == "query":
            try:
                return self._runner_vectors(texts)
            except Exception as exc:
                raise EmbeddingError(
                    f"the question could not be embedded by {self.name}: {exc}") from exc
        try:
            out = self._runner_vectors(texts)
            self.ok += len(out)
            self.down = 0
            return out
        except Exception as exc:
            if len(texts) == 1:
                self.failed += 1
                # Files with a rejected passage are read again on every run, so
                # rejected passages must not add up to a stop. Only a runner that
                # also fails on a plain text, eight times in a row, ends the build.
                self.down = 0 if self._runner_works() else self.down + 1
                if self.down >= 8:
                    raise RuntimeError(
                        f"embedder failing persistently ({self.failed} single-text "
                        f"failures, {self.ok} ok): {exc}. Restart it "
                        "(`pkill -f 'ollama serve'; ollama serve &`) and re-run — "
                        "the index build is idempotent by file hash."
                    ) from exc
                return [None]
            mid = len(texts) // 2

            return self.encode(texts[:mid]) + self.encode(texts[mid:])

HARVEST_ROOTS = []

PROSE_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".org", ".adoc"}
PDF_SUFFIXES = {".pdf"}
OFFICE_SUFFIXES = {".docx", ".doc", ".rtf", ".odt", ".pages", ".epub"}
HTML_SUFFIXES = {".html", ".htm"}
HARVEST_SUFFIXES = PROSE_SUFFIXES | PDF_SUFFIXES | OFFICE_SUFFIXES | HTML_SUFFIXES

HARVEST_EXCLUDE_DIRS = EXCLUDE_DIR_NAMES | {
    "worktrees",
    ".hypothesis",
    ".ruff_cache",
    ".mypy_cache",
    ".pytest_cache",
    ".tox",
    ".nox",
    ".eggs",
    ".build",
    ".gradle",
    ".stack-work",
    ".terraform",
    ".turbo",
    ".parcel-cache",
    ".svelte-kit",
    ".docusaurus",
    ".sass-cache",
    ".serverless",
    ".vagrant",
    ".cache",
    ".yarn",
    ".pnpm-store",
    ".cargo",
    ".rustup",
    ".npm",
    ".idea",
    ".next",
    ".nuxt",
    "DerivedData",
    "Pods",
    "Carthage",
    "bower_components",
    "htmlcov",
    "dist",
    "build",
    "out",
    "target",
    "cloned",
    "heartbeats",
    "vm",
    "Applications",
    "Library",

    "telegram_exports",
    "Telegram Exports",
    "WhatsApp Exports",

    "logins",
    "Logins",
}

HARVEST_EXCLUDE_DIR_EXTRA_RE = None

HARVEST_EXCLUDE_DIR_RE = re.compile(
    r".+[-_]worktrees$|\.egg-info$|^Telegram_DataExport|^WhatsApp Chat|"
    r"(?i:^\.secrets)")

HARVEST_EXCLUDE_PREFIXES = list(EXCLUDE_PREFIXES)
RESTRICTED_PATH_RE = re.compile(
    r"team[-_]?inter|infini(?:da|ha|bo)|^/Volumes/[^/]+/"
    r"(?:code|vm|#recycle|from_ext_drives|cloud/docs|personal_quarantine[^/]*)(?:/|$)", re.I
)

MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_PDF_BYTES = 80 * 1024 * 1024

# Long books in full. Off unless the user turns it on for a folder; these limits
# apply only there.
FULL_BOOKS_SETTINGS = "full_books.json"
MAX_FULL_EPUB_BYTES = 100 * 1024 * 1024
MAX_FULL_EPUB_UNPACKED = 500 * 1024 * 1024
MAX_BOOK_CHUNKS = 5000


def full_book_folders(kb_root: Path | None = None) -> list[str]:
    path = (kb_root or KB_ROOT) / FULL_BOOKS_SETTINGS
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:
        stored = None
    # An unreadable setting must not pass for "off": that would delete rows.
    if not isinstance(stored, list) or not all(isinstance(f, str) for f in stored):
        raise SystemExit(f"cannot read {path}; fix or remove it")
    return stored


def set_full_books(folder: Path, on: bool) -> None:
    folders = set(full_book_folders()) - {str(folder)}
    if on:
        folders.add(str(folder))
    path = KB_ROOT / FULL_BOOKS_SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(sorted(folders), ensure_ascii=False), encoding="utf-8")
    staged.replace(path)


def under_full_books(path: str | Path, folders: list[str]) -> bool:
    return any(Path(path).is_relative_to(folder) for folder in folders)

NON_PROSE_NAMES = {
    "dockerfile", "containerfile", "makefile", "gnumakefile", "cmakelists",
    "license", "licence", "licence-mit", "license-mit", "copying", "copyright",
    "codeowners", "notice", "authors", "contributors", "maintainers", "owners",
    "version", "cname", "procfile", "gemfile", "rakefile", "brewfile",
    "vagrantfile", "jenkinsfile", "gradlew", "mvnw", "configure", "config",
    "head", "orig_head", "fetch_head", "packed-refs", "description", "exclude",
    "index", "gitignore", "gitattributes", "gitmodules", "dockerignore",
    "npmignore", "eslintrc", "prettierrc", "babelrc", "editorconfig", "env",
    "htaccess", "ds_store", "thumbs", "pyvenv", "requirements", "constraints",
    "manifest", "pipfile", "justfile", "taskfile", "caddyfile", "nginx",
    "known_hosts", "authorized_keys", "hosts", "crontab", "profile", "bashrc",
    "zshrc", "zprofile", "inputrc", "netrc", "gitconfig", "npmrc", "yarnrc",
    "install", "install-sh", "setup", "run", "start", "stop", "build", "test",
    "entrypoint", "healthcheck", "todo",
}

HEX_NAME = re.compile(r"^[0-9a-f]{8,}$")

def non_prose_name(name: str) -> bool:

    return name.lower().lstrip(".") in NON_PROSE_NAMES

CODE_LINE_START = (
    "import ", "from ", "def ", "class ", "function ", "#include", "package ",
    "var ", "const ", "let ", "public ", "private ", "protected ", "return ",
    "if (", "for (", "while (", "} else", "export ", "require(", "use ",
    "@import", "<?php", "using ", "namespace ", "func ", "impl ", "fn ",
)

def looks_like_prose(text: str) -> tuple[bool, str]:

    if len(text) < 200:
        return False, "too-short"
    if text.lstrip().startswith("#!"):
        return False, "shebang"
    alpha_space = sum(1 for c in text if c.isalpha() or c.isspace())
    if alpha_space / len(text) < 0.60:
        return False, "low-letter-ratio"
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return False, "blank"
    code = 0
    for l in lines:
        s = l.strip()
        if s.endswith((";", "{", "}", ":=", "=>", "),")) or s.startswith(CODE_LINE_START):
            code += 1
    if code / len(lines) > 0.25:
        return False, "looks-like-code"
    words = re.findall(r"[A-Za-zА-Яа-яЁё֐-׿]{3,}", text)
    if len(words) < 30:
        return False, "few-words"

    seps = sum(1 for l in lines[:200] if l.count(",") >= 4 or l.count("\t") >= 3)
    if seps / min(len(lines), 200) > 0.6:
        return False, "tabular-data"
    return True, "prose"

SCRIPT_BLOCK = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
TAG = re.compile(r"<[^>]+>")

def html_to_text(raw: str) -> tuple[str, str]:

    stripped = SCRIPT_BLOCK.sub(" ", raw)
    if raw and (len(raw) - len(stripped)) / len(raw) > 0.35:
        return "", "script-heavy"
    text = TAG.sub(" ", stripped)
    text = re.sub(r"&nbsp;?", " ", text)
    text = re.sub(r"&(amp|lt|gt|quot|#39);", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip()
    if raw and len(text) / len(raw) < 0.10:
        return "", "no-prose"
    return text, "html"

HE_RE = re.compile(r"[֐-׿]")
RU_RE = re.compile(r"[А-Яа-яЁё]")

def detect_lang(text: str) -> str:

    sample = text[:20000]
    he = len(HE_RE.findall(sample))
    ru = len(RU_RE.findall(sample))
    en = sum(1 for c in sample if "a" <= c.lower() <= "z")
    total = he + ru + en
    if total < 20:
        return "?"
    if he / total > 0.25:
        return "he"
    if ru / total > 0.25:
        return "ru"
    return "en"

LIBRARY_PRODUCERS = re.compile(
    r"(arxiv|springer|elsevier|ieee|acm|wiley|oreilly|o'reilly|manning|packt|"
    r"pearson|mcgraw|taylor|dvips|pdftex|latex|xetex|luatex|tex live|"
    r"acrobat distiller)", re.I
)
OWN_PRODUCERS = re.compile(
    r"(word|microsoft|google|docs|pages|quartz|skia|chromium|libreoffice|"
    r"openoffice|scanner|scansnap|epson|canon|hp |xerox|iphone|preview|"
    r"macos|cairo|reportlab|wkhtmltopdf|weasyprint|typst|pandoc)", re.I
)

_LIB = None

def _run(cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    import subprocess

    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception as exc:
        return 1, f"__error__:{exc.__class__.__name__}"
    return p.returncode, p.stdout.decode("utf-8", "replace")

_PDFKIT = r"""
ObjC.import("PDFKit");
function run(args) {
    const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(args[0]));
    if (doc.isNil()) return "{}";
    if (doc.isLocked || doc.isEncrypted) return '{"encrypted":"yes"}';
    if (args[1] === "meta") {
        const meta = {pages: String(doc.pageCount), encrypted: "no"};
        const attrs = doc.documentAttributes;
        if (attrs.isNil()) return JSON.stringify(meta);
        for (const key of ["Producer", "Creator", "Author", "Title"]) {
            const value = ObjC.unwrap(attrs.objectForKey(key));
            if (typeof value === "string") meta[key.toLowerCase()] = value;
        }
        return JSON.stringify(meta);
    }
    const count = args[1] === "library" ? Math.min(2, doc.pageCount) : doc.pageCount;
    const pages = [];
    let length = 0;
    for (let i = 0; i < count && length < 8388608; i++) {
        const page = doc.pageAtIndex(i);
        if (page.isNil()) return "{}";
        const text = ObjC.unwrap(page.string) || "";
        pages.push(text);
        length += text.length;
    }
    return JSON.stringify({text: pages.join("\n\f")});
}
"""

def _use_pdfkit() -> bool:
    return sys.platform == "darwin" and not (
        shutil.which("pdfinfo") and shutil.which("pdftotext")
    )

def _pdfkit(path: Path, action: str) -> dict:
    rc, out = _run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _PDFKIT,
                    str(path.absolute()), action], timeout=60 if action == "meta" else 180)
    if rc:
        return {}
    try:
        result = json.loads(out)
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}

def pdf_meta(path: Path) -> dict:

    if _use_pdfkit():
        return _pdfkit(path, "meta")
    rc, out = _run(["pdfinfo", str(path)], timeout=60)
    if rc != 0:
        return {}
    meta: dict = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip()
    return meta

def pdf_tier(meta: dict, size: int) -> str:

    try:
        pages = int(meta.get("pages", "0"))
    except ValueError:
        pages = 0
    producer = f"{meta.get('producer', '')} {meta.get('creator', '')}"
    if OWN_PRODUCERS.search(producer) and pages <= 120:
        return "full"
    if pages > 60 or LIBRARY_PRODUCERS.search(producer):
        return "library"
    if size > 12 * 1024 * 1024:
        return "library"
    return "full"

def extract_pdf(path: Path, tier: str) -> tuple[str, str]:

    if _use_pdfkit():
        result = _pdfkit(path, tier)
        if result.get("encrypted") == "yes":
            return "", "pdf-encrypted"
        text = result.get("text")
        if not isinstance(text, str):
            return "", "pdf-unreadable"
        return (text, "pdfkit") if text.strip() else ("", "no-text-layer")
    cmd = ["pdftotext", "-layout", "-enc", "UTF-8"]
    if tier == "library":
        cmd += ["-f", "1", "-l", "2"]
    cmd += [str(path), "-"]
    rc, out = _run(cmd, timeout=180)
    if rc != 0:
        return "", f"pdftotext-failed:{out[:40]}" if out.startswith("__error__") else "pdftotext-failed"
    if not out.strip():
        return "", "no-text-layer"
    return out, "pdftotext"

def extract_office(path: Path) -> tuple[str, str]:
    suffix = path.suffix.lower()
    if suffix in {".docx", ".doc", ".rtf", ".odt"}:
        rc, out = _run(["textutil", "-convert", "txt", "-stdout", str(path)], timeout=120)
        if rc == 0 and out.strip():
            return out, "textutil"
        rc, out = _run(["pandoc", "-t", "plain", "--wrap=none", str(path)], timeout=120)
        if rc == 0 and out.strip():
            return out, "pandoc"
        return "", "office-unreadable"
    if suffix == ".epub":
        rc, out = _run(["pandoc", "-f", "epub", "-t", "plain", "--wrap=none", str(path)], timeout=180)
        if rc == 0 and out.strip():
            return out, "pandoc-epub"
        return "", "epub-unreadable"
    if suffix == ".pages":

        rc, out = _run(["textutil", "-convert", "txt", "-stdout", str(path)], timeout=120)
        if rc == 0 and out.strip():
            return out, "textutil-pages"
        return "", "pages-unreadable"
    return "", f"no-extractor:{suffix}"

def read_text_file(path: Path) -> tuple[str, str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return "", f"read-error:{exc.__class__.__name__}"
    if b"\x00" in raw[:65536]:
        return "", "binary"
    return raw.decode("utf-8", "replace"), "read"

def extract_any(path: Path, kind: str, tier: str = "full") -> tuple[str, str]:

    if kind in ("md", "txt", "noext"):
        return read_text_file(path)
    if kind == "pdf":
        return extract_pdf(path, tier)
    if kind == "html":
        raw, note = read_text_file(path)
        if not raw:
            return "", note
        return html_to_text(raw)
    return extract_office(path)
