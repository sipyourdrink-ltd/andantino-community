"""Local, page-level OCR for the Andantino bundle. No network or raster files."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

RESOURCES = Path(__file__).resolve().parent.parent
HELPER = RESOURCES.parent / "Helpers" / "AndantinoOCR"
LANG_DATA = RESOURCES / "tessdata"
# Bound aggregate memory and CPU when multiple harvest workers scan at once.
_SLOTS = threading.BoundedSemaphore(2)
_VERSION = "vision-fast-tess-1"
_NON_LATIN = re.compile(r"[А-Яа-яЁёא-ת]")
_BIDI = str.maketrans("", "", "\u200e\u200f\u202a\u202b\u202c\u202d\u202e")


def _bundled() -> bool:
    # OCR is optional when the engine runs directly from a source checkout.
    return RESOURCES.parts[-2:] == ("Contents", "Resources")


def _language_files_available() -> bool:
    files = (LANG_DATA / f"{lang}.traineddata" for lang in ("eng", "rus", "heb"))
    return all(os.path.isfile(file) and os.access(file, os.R_OK) for file in files)


def _run(args: list[str], *, data: bytes = b"", timeout: int = 12) -> bytes | None:
    """A successful decoder may emit no text. Reserve None for a failed process."""
    try:
        child = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=timeout,
                               env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        return child.stdout if child.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _tesseract() -> None:
    """Read one bounded grayscale frame from our helper. Isolate the native decoder."""
    from tesserocr import PSM, PyTessBaseAPI

    width, height, stride = map(int, sys.stdin.buffer.readline(80).split())
    if not (0 < width <= 2700 and 0 < height <= 2700 and width <= stride <= 4096):
        raise ValueError("invalid raster dimensions")
    pixels = sys.stdin.buffer.read(height * stride)
    if len(pixels) != height * stride:
        raise ValueError("incomplete raster")

    def read(langs: str) -> tuple[str, int]:
        with PyTessBaseAPI(path=str(LANG_DATA), lang=langs, psm=PSM.SINGLE_BLOCK) as api:
            # Tesseract can start with only a subset of the requested languages.
            if _bundled() and not set(langs.split("+")).issubset(api.GetLoadedLanguages()):
                raise RuntimeError("Incomplete OCR language data")
            api.SetImageBytes(pixels, width, height, 1, stride)
            return api.GetUTF8Text().translate(_BIDI).strip(), api.MeanTextConf()

    text, confidence = read("eng+rus+heb")
    # A Hebrew page can acquire spurious Latin words during multilingual decoding.
    letters = sum(ch.isalpha() for ch in text)
    if letters >= 8 and sum("א" <= ch <= "ת" for ch in text) >= letters * .85:
        candidate, score = read("heb")
        if score >= confidence and len(candidate) >= .8 * len(text):
            text, confidence = candidate, score
    if text and confidence >= 45:
        sys.stdout.buffer.write(text.encode("utf-8"))


def recognize(path: Path, page: int, *, diagnostics: dict | None = None) -> tuple[str, str]:
    """Prefer Vision for English. Check other scripts even if Vision produced Latin text."""
    with _SLOTS:
        args = [str(path.absolute()), str(page)]
        result = _run([str(HELPER), "scan", *args])
        angle, separator, content = (result or b"").partition(b"\n")
        valid_scan = separator == b"\n" and angle in (b"0", b"90", b"270")
        vision = content.decode("utf-8", "replace").strip() if valid_scan else ""
        render = {b"90": "gray90", b"270": "gray270"}.get(angle, "gray")
        languages = _language_files_available()
        frame = _run([str(HELPER), render, *args]) if languages else None
        decoded = None
        if frame:
            decoded = _run([sys.executable, "-IB", str(Path(__file__).resolve())],
                           data=frame, timeout=20)
        if diagnostics is not None:
            if not valid_scan or (languages and not frame):
                diagnostics.setdefault("ocr_issue", "ocr-helper-unavailable")
            elif decoded is None:
                diagnostics.setdefault("ocr_issue", "ocr-languages-unavailable")
        other = (decoded or b"").decode("utf-8", "replace").strip()
    if other and (not vision or len(_NON_LATIN.findall(other)) >= 3):
        return other, "tesseract"
    return (vision, "vision") if vision else ("", "")


def revision(text: str, pages: list[int]) -> str:
    value = json.dumps([_VERSION, pages, text], ensure_ascii=False)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cache_path(cache: Path, sha: str, tier: str) -> Path:
    return cache / sha[:2] / f"{sha}.{tier}.{_VERSION}.json"


def _cached(cache: Path, sha: str, tier: str) -> tuple[str, dict] | None:
    try:
        record = json.loads(_cache_path(cache, sha, tier).read_text(encoding="utf-8"))
        if not isinstance(record, dict) or set(record) != {
            "ocr_pages", "ocr_engines", "ocr_unread", "ocr_revision"
        }:
            return None
        pages = record["ocr_pages"]
        engines = record["ocr_engines"]
        if (not isinstance(pages, list) or not pages or record["ocr_unread"] != 0
                or not all(type(n) is int and 1 <= n <= 120 for n in pages)
                or pages != sorted(set(pages)) or not isinstance(engines, dict)
                or set(engines) != {str(n) for n in pages}
                or any(v not in ("vision", "tesseract") for v in engines.values())):
            return None
        digest = record["ocr_revision"]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            return None
        text = (cache / sha[:2] / f"{sha}.{digest}.txt").read_text(encoding="utf-8")
        if revision(text, record["ocr_pages"]) == digest:
            return text, record
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as f:
        try:
            f.write(text)
            f.flush()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def store(cache: Path, sha: str, tier: str, text: str, info: dict) -> Path:
    """Called only after the normal document exclusion and sensitivity checks."""
    dest = cache / sha[:2] / (sha + "." + info["ocr_revision"] + ".txt")
    if not dest.exists() or dest.read_bytes() != text.encode("utf-8"):
        _write(dest, text)
    # A degraded Vision result must be retried after the bundle is repaired.
    if not info["ocr_unread"] and not info.get("ocr_issue"):
        _write(_cache_path(cache, sha, tier), json.dumps(info))
    return dest


def enrich(path: Path, text: str, note: str, page_count: str, tier: str,
           cache: Path, sha: str) -> tuple[str, dict]:
    if note not in ("pdfkit", "pdftotext", "no-text-layer"):
        return text, {}
    try:
        total = int(page_count)
    except (TypeError, ValueError):
        return text, {}
    if tier == "library":
        total = min(total, 2)
    if not 1 <= total <= 120:
        return text, {}
    # Poppler adds a final form feed. PDFKit only separates adjacent pages.
    pages = text.split("\f") if text else [""] * total
    if note == "pdftotext" and pages[-1] == "":
        pages.pop()
    if len(pages) != total:
        return text, {}  # Never guess the page number of an excerpt.
    todo = [i for i, page in enumerate(pages) if not page.strip()]
    if not todo:
        return text, {}
    bundled = _bundled()
    if not os.path.isfile(HELPER) or (bundled and not os.access(HELPER, os.X_OK)):
        if bundled:
            return text, {"ocr_issue": "ocr-helper-unavailable", "ocr_unread": len(todo)}
        return text, {}
    cached = _cached(cache, sha, tier)
    if cached and cached[1]["ocr_pages"] == [i + 1 for i in todo]:
        if bundled and not _language_files_available():
            cached[1]["ocr_issue"] = "ocr-languages-unavailable"
        return cached
    engines: dict[str, str] = {}
    recognized = []
    diagnostics = {}
    for i in todo:
        result, engine = recognize(path, i + 1, diagnostics=diagnostics if bundled else None)
        if result.strip():
            pages[i] = result.replace("\f", "\n")
            recognized.append(i + 1)
            engines[str(i + 1)] = engine
    if not recognized:
        if text.strip() or diagnostics:
            diagnostics["ocr_unread"] = len(todo)
        return text, diagnostics
    enriched = "\f".join(pages)
    return enriched, {
        **diagnostics,
        "ocr_pages": recognized, "ocr_engines": engines,
        "ocr_unread": len(todo) - len(recognized),
        "ocr_revision": revision(enriched, recognized),
    }


if __name__ == "__main__":
    _tesseract()
