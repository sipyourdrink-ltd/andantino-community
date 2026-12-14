"""The engine CLIs should explain their options before an index is selected."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ENGINE = Path(__file__).resolve().parents[1] / "engine"
# A distinctive option in each help page and a valid operation requiring a root.
COMMANDS = (
    ("kb_query.py", "--mode", ("orchard",)),
    ("kb_serve.py", "--port", ("--port", "0")),
    ("kb_harvest.py", "--phase", ("--phase", "walk", "--root", ".")),
    ("kb_index.py", "--dry-run", ("--dry-run",)),
)


class CLITests(unittest.TestCase):
    def run_cli(self, script, *args, **env):
        # No inherited index, user caches, third-party packages or bytecode.
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                [sys.executable, "-IBS", ENGINE / script, *args],
                cwd=home, env={"HOME": home, "PATH": os.defpath, **env},
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(list(Path(home).iterdir()), [])
            return result

    def test_help_without_an_index(self):
        for script, option, _ in COMMANDS:
            for flag in ("--help", "-h"):
                with self.subTest(script=script, flag=flag):
                    result = self.run_cli(script, flag)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"usage: {script}", result.stdout)
                    self.assertIn(option, result.stdout)
                    self.assertIn("KB_ROOT", result.stdout)
                    self.assertEqual(result.stderr, "")

    def test_operations_require_an_absolute_root(self):
        for script, _, args in COMMANDS:
            for env in ({}, {"KB_ROOT": "relative"}):
                with self.subTest(script=script, env=env):
                    result = self.run_cli(script, *args, **env)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("KB_ROOT", result.stderr)
                    self.assertIn("absolute", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_invalid_root_flag_does_not_fall_back_to_working_directory(self):
        for flag in ("--kb-root=", "--kb-root=relative"):
            with self.subTest(flag=flag):
                result = self.run_cli("kb_harvest.py", "--phase", "walk", "--root", ".", flag)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--kb-root", result.stderr)
                self.assertIn("absolute", result.stderr)

    def test_harvest_uses_explicit_root_before_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            selected = Path(folder) / "selected index"
            inherited = Path(folder) / "inherited index"
            walk = ("kb_harvest.py", "--phase", "walk", "--root", ".")
            result = self.run_cli(*walk, "--kb-root", str(selected), KB_ROOT=str(inherited))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((selected / "harvest/candidates.jsonl").is_file())
            self.assertFalse(inherited.exists())

            result = self.run_cli(*walk, KB_ROOT=str(inherited))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((inherited / "harvest/candidates.jsonl").is_file())
