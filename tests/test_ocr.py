"""No user data, Vision service, network or language files needed."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_harvest as harvest
    import kb_ocr as ocr
    import kb_readiness as readiness
    import kb_serve as serve


class PageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "sample.pdf"
        self.path.write_bytes(b"fixture")
        self.cache = self.root / "cache"
        self.sha = harvest.K.sha256_file(self.path)
        self.enterContext(patch.object(ocr, "HELPER", self.path))
        self.enterContext(patch.object(ocr, "LANG_DATA", self.root))

    def enrich(self, text="", note="no-text-layer", count="1", tier="full"):
        return ocr.enrich(self.path, text, note, count, tier, self.cache, self.sha)

    def test_no_guessing_and_native_text_untouched(self):
        with patch.object(ocr, "recognize") as scan:
            for text, note, count in [
                ("one\ftwo", "pdfkit", "2"), ("one\f", "pdftotext", "1"),
                ("", "pdf-encrypted", "1"), ("", "pdf-unreadable", "1"),
                ("", "no-text-layer", "0"), ("", "no-text-layer", "unknown"),
                ("", "no-text-layer", "121"), ("one\f", "pdfkit", "3"),
            ]:
                self.assertEqual(self.enrich(text, note, count), (text, {}))
            with patch.object(ocr, "HELPER", self.root / "missing"):
                self.assertEqual(self.enrich(), ("", {}))
            scan.assert_not_called()

    def test_mixed_pages_pdfkit_and_poppler(self):
        for source, note in [("native\n\f\flast", "pdfkit"), ("native\n\f\flast\f", "pdftotext")]:
            with patch.object(ocr, "recognize", return_value=("one\ftwo", "vision")) as scan:
                text, meta = self.enrich(source, note, "3")
                self.assertEqual(text, "native\n\fone\ntwo\flast")
                self.assertEqual(meta["ocr_pages"], [2])
                self.assertEqual(meta["ocr_engines"], {"2": "vision"})
                scan.assert_called_once_with(self.path, 2, diagnostics=None)

    def test_library_limit_and_incomplete_pages_retry(self):
        with patch.object(ocr, "recognize", side_effect=[("", ""), ("two", "vision")]) as scan:
            text, meta = self.enrich(count="452", tier="library")
            self.assertEqual(scan.call_args_list,
                             [call(self.path, n, diagnostics=None) for n in (1, 2)])
            self.assertEqual(text, "\ftwo")
            self.assertEqual(meta["ocr_unread"], 1)
            ocr.store(self.cache, self.sha, "library", text, meta)
            self.assertIsNone(ocr._cached(self.cache, self.sha, "library"))

    def test_partial_mixed_document_keeps_native_text_and_warns(self):
        with patch.object(ocr, "recognize", return_value=("", "")):
            text, meta = self.enrich("native\f", "pdfkit", "2")
        self.assertEqual(text, "native\f")
        self.assertEqual(meta, {"ocr_unread": 1})
        files = {str(self.path): readiness.Candidate(self.sha, None, True)}
        report = readiness.complete(self.root, files, set(files), None).payload
        self.assertEqual(report["ready"], 1)
        self.assertIn("partial-ocr", report["scope_notes"])

    def test_cache_reuses_success_and_rejects_damaged_text(self):
        with patch.object(ocr, "recognize", return_value=("words", "vision")) as scan:
            text, meta = self.enrich()
            dest = ocr.store(self.cache, self.sha, "full", text, meta)
            self.assertEqual(self.enrich(), (text, meta))
            self.assertEqual(scan.call_count, 1)
            self.assertIsNone(ocr._cached(self.cache, self.sha, "library"))
            dest.write_text("broken", encoding="utf-8")
            self.assertEqual(self.enrich(), (text, meta))
            self.assertEqual(scan.call_count, 2)
            ocr.store(self.cache, self.sha, "full", text, meta)
            self.assertEqual(dest.read_text(encoding="utf-8"), text)

    def test_normal_exclusion_check_precedes_persistence(self):
        row = dict(path=str(self.path), kind="pdf", size=7, detected_by="fixture")
        self.enterContext(patch.object(harvest, "CACHE", self.cache))
        self.enterContext(patch.object(harvest.K, "pdf_meta", return_value={"pages": "1"}))
        self.enterContext(patch.object(harvest.K, "extract_any", return_value=("", "no-text-layer")))
        self.enterContext(patch.object(ocr, "recognize", return_value=("exclude this", "vision")))
        with patch.object(harvest.K, "file_verdict", return_value=("exclude", [])) as check:
            result = harvest._one(row)
            check.assert_called_once_with("exclude this")
            self.assertTrue(result["skip"].startswith("credential-sweep"))
            self.assertNotIn("cache", result)
            self.assertFalse(self.cache.exists())

    def test_timeout_blank_and_vision_without_language_files(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 12)):
            self.assertEqual(self.enrich(), ("", {}))
        with patch.object(ocr, "_run", return_value=b"0\nOrchard") as run:
            self.assertEqual(ocr.recognize(self.path, 1), ("Orchard", "vision"))
            self.assertEqual(run.call_count, 1)

    def test_other_scripts_and_rotation(self):
        for lang in ("eng", "rus", "heb"):
            (self.root / f"{lang}.traineddata").touch()
        for candidate in ["Отгрузка", "חשבונית"]:
            with patch.object(ocr, "_run", side_effect=[b"90\nABC", b"frame", candidate.encode()]) as run:
                self.assertEqual(ocr.recognize(self.path, 1), (candidate, "tesseract"))
                self.assertEqual(run.call_args_list[1].args[0][1], "gray90")
        with patch.object(ocr, "_run", side_effect=[b"", b"frame", b"Other"]):
            self.assertEqual(ocr.recognize(self.path, 1), ("Other", "tesseract"))


class BundledOCRTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "sample.pdf"
        self.path.write_bytes(b"fixture")
        self.cache = self.root / "cache"
        resources = self.root / "Test.app/Contents/Resources"
        self.langs = resources / "tessdata"
        self.langs.mkdir(parents=True)
        self.helper = resources.parent / "Helpers/AndantinoOCR"
        self.helper.parent.mkdir()
        self.enterContext(patch.multiple(ocr, RESOURCES=resources, HELPER=self.helper,
                                         LANG_DATA=self.langs))
        self.enterContext(patch.object(harvest, "CACHE", self.cache))

    def harvest(self, text="", pages="1"):
        row = dict(path=str(self.path), kind="pdf", size=7, detected_by="fixture")
        note = "pdfkit" if text else "no-text-layer"
        with (patch.object(harvest.K, "pdf_meta", return_value={"pages": pages}),
              patch.object(harvest.K, "extract_any", return_value=(text, note))):
            return harvest._one(row)

    def report(self, row):
        folder = self.root / "harvest"
        folder.mkdir(exist_ok=True)
        manifest = folder / "manifest.jsonl"
        manifest.write_text(json.dumps(row) + "\n")
        (folder / "skipped.jsonl").touch()
        files = readiness.observed_files(self.root, self.root)
        indexed = set() if row.get("skip") else set(files)
        return manifest, readiness.complete(self.root, files, indexed, None).payload

    def test_missing_or_nonexecutable_helper_only_affects_scanned_pages(self):
        with patch.object(ocr, "_run") as run:
            row = self.harvest()
            self.assertEqual(row["skip"], "ocr-helper-unavailable")
            self.assertNotIn("cache", row)
            manifest, report = self.report(row)
            self.assertEqual(report["skipped"], [{"reason": row["skip"], "count": 1}])
            with self.assertRaisesRegex(serve.NoSelectableText, "AndantinoOCR") as caught:
                serve._report_pdf_skips(manifest)
            self.assertNotIn(str(self.root), str(caught.exception))
            self.helper.touch()
            mixed = self.harvest("native\f", "2")
            self.assertEqual(Path(mixed["cache"]).read_text(), "native\f")
            self.assertEqual(mixed["ocr_unread"], 1)
            self.assertIn("ocr-helper-unavailable", self.report(mixed)[1]["scope_notes"])
            native = self.harvest("native")
            self.assertNotIn("ocr_issue", native)
            self.assertNotIn("skip", native)
            run.assert_not_called()

    def test_missing_language_warns_even_when_vision_succeeds_and_retries_after_repair(self):
        self.helper.touch(mode=0o755)
        for name in ("eng", "rus"):
            (self.langs / f"{name}.traineddata").touch()
        with patch.object(ocr, "_run", return_value=b"0\nOrchard") as run:
            row = self.harvest()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(row["ocr_engines"], {"1": "vision"})
            self.assertEqual(row["ocr_unread"], 0)
            manifest, report = self.report(row)
            self.assertEqual((report["ready"], report["skipped"]), (1, []))
            self.assertIn("ocr-languages-unavailable", report["scope_notes"])
            with patch.object(sys, "stderr", new_callable=io.StringIO) as log:
                serve._report_pdf_skips(manifest)
                self.assertIn("Tesseract", log.getvalue())
                self.assertNotIn("Orchard", log.getvalue())
                self.assertNotIn(str(self.root), log.getvalue())
        with patch.object(ocr, "_run", return_value=b"0\n"):
            self.assertEqual(self.harvest()["skip"], "ocr-languages-unavailable")
        (self.langs / "heb.traineddata").touch()
        with patch.object(ocr, "_run", side_effect=[b"0\nOrchard", b"frame", "חשבונית".encode()]):
            restored = self.harvest()
            self.assertEqual(restored["ocr_engines"], {"1": "tesseract"})
            self.assertNotIn("ocr_issue", restored)
        (self.langs / "heb.traineddata").unlink()
        with patch.object(ocr, "_run") as run:
            cached = self.harvest()
            self.assertEqual(cached["ocr_issue"], "ocr-languages-unavailable")
            self.assertEqual(cached["cache"], restored["cache"])
            run.assert_not_called()

    def test_invalid_language_file_cannot_silently_reduce_the_loaded_set(self):
        decoder = MagicMock()
        api = decoder.PyTessBaseAPI.return_value.__enter__.return_value
        api.GetLoadedLanguages.return_value = ["eng", "rus"]
        api.GetUTF8Text.return_value = ""
        with (patch.dict(sys.modules, tesserocr=decoder),
              patch.object(sys, "stdin", buffer=io.BytesIO(b"1 1 1\nX"))):
            with self.assertRaisesRegex(RuntimeError, "Incomplete OCR language data"):
                ocr._tesseract()
            api.SetImageBytes.assert_not_called()

    def test_decoder_failure_and_genuine_blank_page_are_distinct(self):
        self.helper.touch(mode=0o755)
        for name in ("eng", "rus", "heb"):
            (self.langs / f"{name}.traineddata").touch()
        for status, reason in [(1, "ocr-languages-unavailable"), (0, "no-text-layer")]:
            with self.subTest(status=status), patch.object(subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, b"0\n"),
                    subprocess.CompletedProcess([], 0, b"frame"),
                    subprocess.CompletedProcess([], status, b"")]):
                self.assertEqual(self.harvest()["skip"], reason)
        with patch.object(ocr, "_run", side_effect=[b"invalid\nDiagnostic", b"frame", b""]):
            self.assertEqual(self.harvest().get("skip"), "ocr-helper-unavailable")
        with patch.object(ocr, "_run", side_effect=[b"0\nOrchard", b"frame", b""]):
            row = self.harvest()
            self.assertEqual(row["ocr_engines"], {"1": "vision"})
            self.assertNotIn("ocr_issue", row)


if __name__ == "__main__":
    unittest.main()
