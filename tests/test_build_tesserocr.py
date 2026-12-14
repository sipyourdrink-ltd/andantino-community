"""Offline wheel and build-input checks. No native execution or downloads."""

import hashlib
import io
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build_tesserocr as ocr


def image(*loads, minimum=15 << 16, kind=6, cpu=0x0100000C, load_command=0xC):
    """Thin Mach-O header with LC_BUILD_VERSION and a list of dylib loads."""
    commands = struct.pack("<6I", 0x32, 24, 1, minimum, 27 << 16, 0)
    for path in loads:
        name = path.encode() + b"\0"
        name += b"\0" * (-len(name) % 8)
        commands += struct.pack("<6I", load_command, 24 + len(name), 24, 0, 0, 0) + name
    return struct.pack("<8I", 0xFEEDFACF, cpu, 0, kind, 1 + len(loads), len(commands), 0, 0) + commands


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_download_then_offline_recheck(self):
        manifest = self.root / "inputs.tsv"
        data = b"local source"
        digest = hashlib.sha256(data).hexdigest()
        manifest.write_text(f"{digest}\t{len(data)}\tsource/example\thttps://example.org/example\n")
        self.enterContext(patch.object(ocr, "INPUTS", manifest))
        inputs = self.root / "inputs"
        with patch.object(ocr, "urlopen", return_value=io.BytesIO(data)) as fetch:
            ocr.stage_inputs(inputs, None)
            fetch.assert_called_once()
        with patch.object(ocr, "urlopen", side_effect=AssertionError("unexpected download")):
            ocr.stage_inputs(self.root / "build", inputs)
            self.assertEqual((self.root / "build/source/example").read_bytes(), data)
            for bad in (data + b"!", data.upper()):
                (inputs / "source/example").write_bytes(bad)
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    ocr.stage_inputs(self.root / "bad", inputs)
            self.assertFalse((self.root / "bad").exists())

    def test_failed_build_never_publishes_or_reuses_output(self):
        output = self.root / "wheelhouse"
        with patch.object(sys, "argv", ["tool", "build", str(self.root), str(output)]), \
                patch.object(sys, "stderr", io.StringIO()), patch.object(ocr, "build") as build:
            with self.assertRaises(SystemExit):
                ocr.main()
            self.assertFalse(output.exists())
            output.mkdir()
            (output / "keep").touch()
            with self.assertRaises(SystemExit):
                ocr.main()
            self.assertTrue((output / "keep").exists())
            build.assert_not_called()

    def test_unpack_preserves_notices_and_omits_upstream_extension(self):
        source = self.root / "source"
        source.mkdir()
        with tarfile.open(source / f"{ocr.PACKAGE}.tar.gz", "w:gz") as tar:
            for path in (f"{ocr.PACKAGE}/LICENSE", "tesseract-5.5.4/LICENSE",
                         "leptonica-1.87.0/leptonica-license.txt"):
                member = tarfile.TarInfo(path)
                member.size = len(path)
                tar.addfile(member, io.BytesIO(path.encode()))
        with zipfile.ZipFile(source / ocr.UPSTREAM, "w") as wheel:
            wheel.writestr(ocr.EXTENSION, b"upstream")
            wheel.writestr(f"{ocr.LIBS}/test.dylib", b"library")
        patents = b"----- libwebp-1.6.0-PATENTS -----\npatents\n"
        appendix = b"ANDANTINO OCR THIRD-PARTY NOTICES\ncredits\n"
        notices = patents + b"The bundled OCR native libraries ...\n" + appendix
        (source / "P6-THIRD_PARTY_NOTICES.txt").write_bytes(notices)
        ocr.unpack(self.root)
        self.assertFalse((self.root / "upstream" / ocr.EXTENSION).exists())
        self.assertEqual((self.root / "upstream" / ocr.LIBS / "test.dylib").read_bytes(), b"library")
        licenses = self.root / "src" / ocr.PACKAGE / ".wheel-licenses"
        self.assertEqual((licenses / "WebP-1.6.0-PATENTS.txt").read_bytes(), patents)
        self.assertEqual((licenses / "OCR-THIRD-PARTY-NOTICES.txt").read_bytes(), appendix)

    def test_wrong_architecture_and_real_minimum_above_15_0(self):
        for payload in (image(cpu=0x01000007), image(minimum=0x0F0800), image(minimum=0x0F0001)):
            with self.assertRaises(ValueError):
                ocr.dependencies("lib.dylib", payload)
        self.assertEqual(ocr.dependencies("lib.dylib", image(minimum=12 << 16)), set())

    def test_external_loads_including_weak_and_reexport(self):
        for command in (0xC, 0x80000018, 0x8000001F, 0x20, 0x80000023):
            with self.assertRaisesRegex(ValueError, "External"):
                ocr.dependencies("lib.dylib", image("@rpath/lib.dylib", load_command=command))

    def wheel(self, **changes):
        # A single dependency chain makes missing transitive libraries and orphans visible.
        files = {ocr.EXTENSION: image("@loader_path/.dylibs/lib0.dylib", kind=8),
                 f"{ocr.DIST}/WHEEL": f"Tag: {ocr.TAG}\nBuild: 1\n".encode()}
        files.update(dict.fromkeys(ocr.LICENSES, b"license"))
        for i in range(10):
            load = f"@loader_path/lib{i+1}.dylib" if i < 9 else "/usr/lib/libSystem.B.dylib"
            files[f"{ocr.LIBS}/lib{i}.dylib"] = image(load)
        files.update(changes)
        path = self.root / ocr.CANDIDATE
        with zipfile.ZipFile(path, "w") as wheel:
            for name, data in files.items():
                if data is not None:
                    wheel.writestr(name, data)
        self.enterContext(patch.object(ocr, "SHA256", hashlib.sha256(path.read_bytes()).hexdigest()))
        return path

    def test_complete_wheel_and_installed_hidden_files(self):
        path = self.wheel()
        with patch.object(sys, "argv", ["tool", "verify", str(self.root)]), \
                patch.object(sys, "stdout", io.StringIO()) as output:
            ocr.main()
        self.assertEqual(output.getvalue(), f"tesserocr==2.13.0 --hash=sha256:{ocr.SHA256}\n")
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            with zipfile.ZipFile(path) as wheel:
                wheel.extractall(site)
            ocr.verify(self.root, site)
            for name in (f"{ocr.LIBS}/lib5.dylib", f"{ocr.DIST}/licenses/.wheel-licenses/OCR-THIRD-PARTY-NOTICES.txt"):
                file = site / name
                data = file.read_bytes()
                file.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "Installed file"):
                    ocr.verify(self.root, site)
                file.write_bytes(data)

    def test_required_notices_and_build_number(self):
        self.wheel(**{f"{ocr.DIST}/licenses/.wheel-licenses/WebP-1.6.0-PATENTS.txt": None})
        with self.assertRaisesRegex(ValueError, "licenses"):
            ocr.verify(self.root)
        self.wheel(**{f"{ocr.DIST}/WHEEL": f"Tag: {ocr.TAG}\n".encode()})
        with self.assertRaisesRegex(ValueError, "build"):
            ocr.verify(self.root)

    def test_missing_transitive_load_unreachable_library_or_high_minimum(self):
        for bad in (image("@loader_path/missing.dylib"), image(), image(minimum=0x0F0800)):
            self.wheel(**{f"{ocr.LIBS}/lib5.dylib": bad})
            with self.assertRaises(ValueError):
                ocr.verify(self.root)

    def test_upstream_wheel_or_different_bytes_under_correct_name(self):
        path = self.wheel()
        upstream = self.root / ocr.UPSTREAM
        upstream.touch()
        with self.assertRaisesRegex(ValueError, "Expected only"):
            ocr.verify(self.root)
        upstream.replace(path)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ocr.verify(self.root)
