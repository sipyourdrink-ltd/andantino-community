"""Opt-in short-lived readers must finish cleanup before accepting another call."""

import asyncio
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import andantino_http as http


PROGRAM = """
import json, os, sys
for line in sys.stdin:
    print(json.dumps({'id': 1, 'result': {'isError': False, 'pid': os.getpid()}}), flush=True)
"""


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_zero_idle_reaps_before_return_and_serializes_concurrent_calls(self):
        with tempfile.TemporaryDirectory() as root:
            reader = http.Reader(Path(root) / "index", Path(root) / "library", idle_seconds=0)
            self.addAsyncCleanup(reader.close)
            children, live_at_spawn = [], []
            spawn = asyncio.create_subprocess_exec

            async def record(*args, **kwargs):
                live_at_spawn.append(sum(child.returncode is None for child in children))
                child = await spawn(*args, **kwargs)
                children.append(child)
                return child

            with patch.object(http.bridge, "reader_command", return_value=(
                    [sys.executable, "-IB", "-c", PROGRAM], {})), \
                    patch.object(asyncio, "create_subprocess_exec", side_effect=record):
                results = await asyncio.gather(reader.call("status", {}), reader.call("status", {}))
            self.assertEqual(live_at_spawn, [0, 0])
            self.assertEqual(len({result["pid"] for result in results}), 2)
            self.assertTrue(all(child.returncode is not None for child in children))
            self.assertIsNone(reader.process)
            self.assertIsNone(reader.scratch)
            self.assertIsNone(reader.timer)

    async def test_default_reuses_one_reader_until_explicit_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            reader = http.Reader(Path(root) / "index", Path(root) / "library")
            self.addAsyncCleanup(reader.close)
            with patch.object(http.bridge, "reader_command", return_value=(
                    [sys.executable, "-IB", "-c", PROGRAM], {})):
                first = await reader.call("status", {})
                child, old_timer = reader.process, reader.timer
                second = await reader.call("status", {})
            self.assertEqual(first, second)
            self.assertIs(reader.process, child)
            self.assertIsNone(child.returncode)
            self.assertTrue(old_timer.cancelled())
            remaining = reader.timer.when() - asyncio.get_running_loop().time()
            self.assertGreater(remaining, 119)
            self.assertLessEqual(remaining, 120)
            await reader.close()
            self.assertIsNotNone(child.returncode)
            self.assertIsNone(reader.scratch)
            self.assertIsNone(reader.timer)

    async def test_zero_idle_cancellation_reaps_worker_and_propagates(self):
        with tempfile.TemporaryDirectory() as root:
            reader = http.Reader(Path(root) / "index", Path(root) / "library", idle_seconds=0)
            self.addAsyncCleanup(reader.close)
            started, children = asyncio.Event(), []
            spawn = asyncio.create_subprocess_exec

            async def record(*args, **kwargs):
                child = await spawn(*args, **kwargs)
                children.append(child)
                started.set()
                return child

            with patch.object(http.bridge, "reader_command", return_value=(
                    [sys.executable, "-IB", "-c", "import time; time.sleep(30)"], {})), \
                    patch.object(asyncio, "create_subprocess_exec", side_effect=record):
                task = asyncio.create_task(reader.call("status", {}))
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertTrue(all(child.returncode is not None for child in children))
            self.assertIsNone(reader.process)
            self.assertIsNone(reader.scratch)
            self.assertIsNone(reader.timer)

    async def test_zero_idle_reader_error_does_not_return_success(self):
        with tempfile.TemporaryDirectory() as root:
            reader = http.Reader(Path(root) / "index", Path(root) / "library", idle_seconds=0)
            self.addAsyncCleanup(reader.close)
            program = PROGRAM.replace("'isError': False", "'isError': True")
            with patch.object(http.bridge, "reader_command", return_value=(
                    [sys.executable, "-IB", "-c", program], {})), self.assertRaises(ValueError):
                await reader.call("status", {})
            self.assertIsNone(reader.process)
            self.assertIsNone(reader.scratch)
            self.assertIsNone(reader.timer)

    def test_reader_lifetime_is_a_bounded_integer(self):
        for seconds in (-1, 121, True, 1.5, None, "0"):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                http.Reader(Path("/index"), Path("/library"), idle_seconds=seconds)

    def test_cli_rejects_out_of_bounds_lifetime_before_loading_secrets(self):
        for seconds in ("-1", "121", "nan", "1.5"):
            proc = subprocess.run([
                sys.executable, "-IB", http.__file__, "--index", "/index", "--library", "/books",
                "--allowed-host", "example.test", "--bearer-file", "/missing-token",
                "--reader-idle-seconds", seconds,
            ], capture_output=True, text=True, timeout=5)
            with self.subTest(seconds=seconds):
                self.assertEqual(proc.returncode, 2)
                self.assertIn("reader-idle-seconds", proc.stderr)
                self.assertNotIn("unrecognized arguments", proc.stderr)
                self.assertNotIn("Cannot load authentication", proc.stderr)

    def test_cli_passes_zero_and_default_to_reader(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            token = root / "token"
            token.write_text("a" * 64)
            args = [http.__file__, "--index", str(root / "index"), "--library", str(root / "books"),
                    "--allowed-host", "example.test", "--bearer-file", str(token)]
            for extra, expected in [([], 120), (["--reader-idle-seconds", "0"], 0)]:
                with self.subTest(expected=expected), patch.object(sys, "argv", args + extra), \
                        patch.object(sys, "platform", "linux"), \
                        patch.object(http, "Reader") as reader, patch.object(http, "application"), \
                        patch.object(http.web, "run_app"):
                    http.main()
                self.assertEqual(reader.call_args.kwargs["idle_seconds"], expected)


if __name__ == "__main__":
    unittest.main()
