"""Exercise PDFKit, Vision and bundled Tesseract against temporary synthetic PDFs."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


WORDS = {
    "en": ("Nectarine", "84962"),
    "ru": ("Малиновый", "58271"),
    "he": ("התפוזים", "32619"),
}


def check(row, words_by_page, ocr_pages):
    name = Path(row["path"]).name
    if row.get("skip") or row.get("ocr_pages", []) != ocr_pages or row.get("ocr_unread", 0):
        raise AssertionError(f"{name}: expected OCR pages {ocr_pages}, got {row}")
    if row.get("pdf_pages") != str(len(words_by_page)):
        raise AssertionError(f"{name}: wrong PDF page count")
    if len(ocr_pages) < len(words_by_page) and "pdfkit" not in row["detected_by"]:
        raise AssertionError(f"{name}: the native text control did not use PDFKit")
    pages = Path(row["cache"]).read_text(encoding="utf-8").split("\f")
    engines = row.get("ocr_engines", {})
    if set(engines) != {str(i) for i in ocr_pages}:
        raise AssertionError(f"{name}: unexpected OCR provenance {engines}")
    for number, (page, terms) in enumerate(zip(pages, words_by_page, strict=True), 1):
        for term in terms:
            if term not in page:
                raise AssertionError(f"{name} page {number}: missing {term!r} in {page!r}")
    print(f"PASS {name} {engines or 'PDFKit'}")
    return set(engines.values())


def run(app, tmp):
    samples = tmp / "samples"
    samples.mkdir()
    kb = tmp / "index"
    kb.mkdir()
    generator = Path(__file__).with_name("OCRSamples.swift")
    subprocess.run(["/usr/bin/swift", generator, samples], check=True, timeout=120)
    script = app / "Contents/Resources/engine/kb_harvest.py"
    cmd = [sys.executable, "-IB", script, "--kb-root", kb, "--phase"]
    # Exercise the Finder path without Poppler, a Tesseract CLI or a user index.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp), "LANG": "en_US.UTF-8"}
    for phase in (["walk", "--root", samples], ["extract", "--jobs", "2"]):
        subprocess.run(cmd + phase, env=env, check=True, timeout=180)
    manifest = kb / "harvest/manifest.jsonl"
    rows = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    docs = {Path(row["path"]).stem: row for row in rows}
    if len(docs) != 10 or len(rows) != len(docs):
        raise AssertionError(f"Expected ten separate fixtures, got {sorted(docs)}")

    engines = set()
    for lang, terms in WORDS.items():
        check(docs[f"text-{lang}"], [terms], [])
        engines.update(check(docs[f"scan-{lang}"], [terms], [1]))
    check(docs["mixed"], [("Orchid", "72941"), *WORDS.values()], [2, 3, 4])
    check(docs["multilingual"], [("Nectarine", "поставку", "חשבונית", "32619")], [1])
    check(docs["rotated"], [("Blueberry", "75619")], [1])
    blank = docs["blank"]
    if blank.get("skip") != "no-text-layer" or blank.get("cache") or blank.get("ocr_pages"):
        raise AssertionError(f"Blank page produced a false match: {blank}")
    print("PASS blank.pdf skipped")
    if engines != {"vision", "tesseract"}:
        raise AssertionError(f"Expected both OCR engines, got {engines}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True, help="staged macOS app with OCR resources")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="andantino-samples-") as temp:
        run(args.app.resolve(), Path(temp))
