"""Verify the Linux reader on a disposable library, including OS enforcement."""

import asyncio
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))
import andantino_bridge as bridge
import andantino_http as http
import andantino_sandbox as sandbox


def have_landlock():
    return ctypes.CDLL(None).syscall(sandbox._CREATE_RULESET, 0, 0, 1) >= 3


@unittest.skipUnless(sys.platform == "linux", "Linux reader confinement")
class LinuxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.index, self.library = self.root / "index", self.root / "books"
        self.index.mkdir()
        self.library.mkdir()

    def test_clean_environment_and_mac_launcher(self):
        with patch.dict(os.environ, {"SECRET": "private"}), patch.object(sys, "platform", "darwin"):
            command, env = bridge.reader_command(self.index, "/private/tmp/example", ["stdio"])
        self.assertNotIn("SECRET", env)
        self.assertEqual(command[0], "/usr/bin/sandbox-exec")
        self.assertIn(bridge.SANDBOX_PROFILE, command)
        self.assertIn("INDEX=" + str(self.index), command)
        self.assertIn("SCRATCH=/private/tmp/example", command)
        self.assertNotIn("ANDANTINO_LIBRARY", env)

    def test_sandbox_failure_stops_before_index_validation(self):
        with patch.object(sandbox, "_seccomp"), patch.object(sandbox, "_filesystem",
                                                               side_effect=OSError("unavailable")), \
             patch.object(sandbox, "_check"), patch.object(sandbox.C, "CDLL"), \
             patch.object(bridge, "validate_index") as validate, \
             patch.object(sys, "argv", ["bridge", "--index", str(self.index), "stdio"]), \
             patch.dict(os.environ, {"TMPDIR": str(self.root)}), patch.object(sys, "stderr"), \
             self.assertRaises(SystemExit) as stopped:
            bridge.main(sandboxed=True)
        self.assertEqual(stopped.exception.code, 2)
        validate.assert_not_called()

    def test_reader_restrictions(self):
        target = self.index / "record"
        target.write_text("unchanged")
        private = self.root / "private"
        private.write_text("synthetic")
        probe = """
import os, socket, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import andantino_sandbox as sandbox
target, private, scratch = map(Path, sys.argv[2:])
sandbox.restrict(target.parent, scratch)
assert target.read_text() == "unchanged"
(scratch / "sample").write_text("ok")
for operation in (
    lambda: socket.socket(), lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
    lambda: socket.socket(socket.AF_UNIX), lambda: target.write_text("changed"),
    lambda: target.unlink(), lambda: target.chmod(0o600),
    lambda: os.truncate(target, 0), lambda: target.with_suffix(".new").touch(),
    lambda: private.read_text(), lambda: private.write_text("changed"),
):
    try:
        operation()
    except PermissionError:
        continue
    raise AssertionError("sandbox operation unexpectedly succeeded")
"""
        with bridge.reader_scratch(self.index) as scratch:
            result = subprocess.run(
                [sys.executable, "-IB", "-c", probe, ENGINE, target, private, scratch],
                text=True, capture_output=True, timeout=10,
            )
        self.assertEqual(target.read_text(), "unchanged")
        self.assertEqual(private.read_text(), "synthetic")
        if not have_landlock():
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(os.environ.get("GITHUB_ACTIONS"), "CI must enforce Landlock ABI 3+")
        else:
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_index_scope_and_full_passage(self):
        source = self.library / "example.md"
        body = ("An orchard in summer. " * 180)[:3779] + " Sunrise at the gate."
        self.assertEqual(len(body), 3800)
        source.write_text("# Garden\n\n" + body)
        ingest = subprocess.run(
            [sys.executable, "-IB", ENGINE / "kb_ingest_fts.py",
             "--index", self.index, "--root", self.library],
            text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(ingest.returncode, 0, ingest.stderr)
        self.assertEqual(json.loads(ingest.stdout)["ready"], 1)
        status = subprocess.run(
            [sys.executable, "-IB", ENGINE / "andantino_bridge.py", "--index", self.index, "status"],
            text=True, capture_output=True, timeout=30,
        )
        if have_landlock():
            self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
            self.assertGreater(json.loads(status.stdout)["chunks"], 0)

            async def search():
                reader = http.Reader(self.index, self.library)
                try:
                    result = await reader.call("search", {"query": "Sunrise"})
                    hit = result["structuredContent"]["hits"][0]
                    self.assertEqual(hit["path"], source.name)
                    self.assertIn("Sunrise", hit["text"])
                finally:
                    await reader.close()

            asyncio.run(search())
        else:
            self.assertNotEqual(status.returncode, 0)
            self.assertIn("error", json.loads(status.stdout))

        # Test readiness independently on runners that block kernel sandbox calls.
        with patch.dict(os.environ, {"KB_ROOT": str(self.index)}):
            import kb_common as common
        with patch.object(common, "LANCE_DIR", self.index / "lance"):
            with self.assertRaises(ValueError):
                bridge.IndexTools(self.index, library=str(self.root))
            tools = bridge.IndexTools(self.index, library=str(self.library))
            hit = tools.search("Sunrise")["hits"][0]
            self.assertEqual(hit["path"], source.name)
            self.assertIn("Garden", hit["heading_path"])
            self.assertGreaterEqual(hit["start_line"], 1)
            self.assertEqual(hit["text"], body)
            local = bridge.IndexTools(self.index).search("Sunrise")["hits"][0]
            self.assertEqual(local["path"], str(source))
            self.assertEqual(len(local["text"]), 1600)
            (self.index / "library-readiness.json").unlink()
            with self.assertRaises(ValueError):
                tools.status()
            with self.assertRaises(ValueError):
                tools.search("Sunrise")
