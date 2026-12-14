"""On-device query translation for cross-language search.

A Russian question whose answer is an English runbook is the weak case of the
hybrid search: the full-text leg has no lexical overlap across scripts, and the
dense leg (qwen3-embedding:0.6b) often ranks the right English chunk outside the
pool. Measured on gold-v2, for two of the five cross-language misses the
cross-encoder scores the expected document 0.97-0.99 -- it would be rank 1 --
but no chunk of it is ever retrieved. The bottleneck is candidate generation in
the query's language, so the fix is to also ask in the document's language.

Translation runs on this Mac through Apple's Translation framework with an
installed language pair (helper: kb_translate.swift, compiled once into
~/.cache/kb/). No network, no model download, nothing leaves the machine. Every
failure (no swiftc, pair not installed, timeout) returns None and the search
runs exactly as it did before. Results are cached by (src, dst, text), so a
repeated question costs nothing.

`start()` launches the helper without waiting, so the caller can run the
original-language legs while the translation is produced and pick it up with
`Pending.result()`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWIFT_SRC = HERE / "kb_translate.swift"
CACHE_DIR = Path(os.environ.get("KB_CACHE_DIR", Path.home() / ".cache" / "kb"))
CACHE_FILE = CACHE_DIR / "translate.json"
TIMEOUT_S = float(os.environ.get("KB_TRANSLATE_TIMEOUT", "8"))

_cache: dict[str, str] | None = None


def _key(src: str, dst: str, text: str) -> str:
    return f"{src}|{dst}|{text}"


def _load() -> dict[str, str]:
    global _cache
    if _cache is None:
        try:
            loaded = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            # A malformed cache is a miss, never a reason to fail the search.
            _cache = ({key: value for key, value in loaded.items()
                       if isinstance(value, str)} if isinstance(loaded, dict) else {})
        except Exception:  # noqa: BLE001 -- missing or torn cache: start empty
            _cache = {}
    return _cache


def _store(src: str, dst: str, text: str, out: str) -> None:
    cache = _load()
    cache[_key(src, dst, text)] = out
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except OSError:
        pass  # a read-only home still gets the in-process cache


def helper() -> Path | None:
    """The compiled helper, built on first use and rebuilt when the source
    changes (the binary name carries the source hash). A packaged copy ships it
    prebuilt beside the source, because a Mac without the developer tools has
    no swiftc. None when it cannot be built -- not macOS, no swiftc -- which
    disables translation, never search."""
    try:
        digest = hashlib.sha256(SWIFT_SRC.read_bytes()).hexdigest()[:12]
    except OSError:
        return None
    prebuilt = SWIFT_SRC.with_name(f"kbtr-{digest}")
    if os.access(prebuilt, os.X_OK):
        return prebuilt
    binary = CACHE_DIR / f"kbtr-{digest}"
    if binary.exists():
        return binary
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.run([swiftc, "-parse-as-library", "-O", str(SWIFT_SRC),
                        "-o", str(binary)], check=True, capture_output=True,
                       timeout=180)
    except Exception:  # noqa: BLE001
        return None
    return binary if binary.exists() else None


class Pending:
    """A translation in flight (or already known from the cache)."""

    def __init__(self, src: str, dst: str, text: str, done: str | None = None,
                 proc: subprocess.Popen | None = None):
        self.src, self.dst, self.text = src, dst, text
        self._done, self._proc = done, proc

    def result(self) -> str | None:
        if self._done is not None or self._proc is None:
            return self._done or None
        proc, self._proc = self._proc, None
        try:
            # stdin was written and closed in start(); the answer is one short
            # line, so it cannot fill the pipe before the helper exits
            rc = proc.wait(timeout=TIMEOUT_S)
            out = proc.stdout.read() if proc.stdout else ""
        except subprocess.TimeoutExpired:
            proc.kill()
            return None
        finally:
            if proc.stdout:
                proc.stdout.close()
        line = (out or "").strip().splitlines()
        if rc != 0 or not line or not line[0].strip():
            return None
        self._done = line[0].strip()
        if self._done.casefold() == self.text.strip().casefold():
            self._done = ""  # "translated" to itself: nothing new to search with
        _store(self.src, self.dst, self.text, self._done)
        return self._done or None


def start(text: str, src: str, dst: str) -> Pending:
    """Begin translating `text` from `src` to `dst`; never raises."""
    text = " ".join(text.split())
    hit = _load().get(_key(src, dst, text))
    if hit is not None:
        return Pending(src, dst, text, done=hit)
    exe = helper()
    if exe is None:
        return Pending(src, dst, text, done="")
    proc = None
    try:
        proc = subprocess.Popen([str(exe), src, dst], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True)
        proc.stdin.write(text + "\n")
        proc.stdin.close()
    except Exception:  # noqa: BLE001 -- e.g. a helper built for a newer macOS dies in dyld first
        if proc is not None:
            proc.kill()
            proc.wait()
        return Pending(src, dst, text, done="")
    return Pending(src, dst, text, proc=proc)


def translate(text: str, src: str, dst: str) -> str | None:
    return start(text, src, dst).result()
