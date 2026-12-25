"""Exercise the deployed Linux image with disposable, synthetic documents."""

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile


ENGINE = Path("/opt/andantino/engine")
sys.path.insert(0, str(ENGINE))
import andantino_http as http
import andantino_sandbox as sandbox


def run(*arguments):
    result = subprocess.run([sys.executable, "-IB", *map(str, arguments)],
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


async def check_reader(index, library):
    reader = http.Reader(index, library)
    try:
        status = await reader.call("status", {})
        assert status["structuredContent"]["chunks"] > 0, status
        result = await reader.call("search", {"query": "quince"})
        hit = result["structuredContent"]["hits"][0]
        assert hit["path"] == "example.md", hit
        assert "quince" in hit["text"], hit
        assert hit["heading_path"] and hit["start_line"] > 0, hit
    finally:
        await reader.close()


def main():
    assert sandbox.C.CDLL(None).syscall(sandbox._CREATE_RULESET, 0, 0, 1) >= 3
    with tempfile.TemporaryDirectory(prefix="andantino-check-") as folder:
        root = Path(folder)
        index, library, scratch = (root / name for name in ("index", "books", "scratch"))
        for path in (index, library, scratch):
            path.mkdir()
        (library / "example.md").write_text(
            "# A synthetic orchard\n\n" + "Pears and quince grow near the gate. " * 80,
            encoding="utf-8")
        report = json.loads(run(ENGINE / "kb_ingest_fts.py", "--index", index, "--root", library))
        assert report["ready"] == 1, report
        asyncio.run(check_reader(index, library))

        record, private = index / "sandbox-record", root / "private-record"
        record.write_text("unchanged", encoding="utf-8")
        private.write_text("synthetic private value", encoding="utf-8")
        probe = '''
import socket, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import andantino_sandbox as sandbox
record, private, scratch = map(Path, sys.argv[2:])
sandbox.restrict(record.parent, scratch)
assert record.read_text() == "unchanged"
(scratch / "allowed").write_text("temporary")
for operation in (
    lambda: socket.socket(),
    lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
    lambda: socket.socket(socket.AF_UNIX),
    lambda: record.write_text("changed"),
    lambda: record.unlink(),
    lambda: record.chmod(0o600),
    lambda: private.read_text(),
):
    try:
        operation()
    except PermissionError:
        continue
    raise AssertionError("reader confinement failed")
'''
        run("-c", probe, ENGINE, record, private, scratch)
        assert record.read_text() == "unchanged"
    print(json.dumps({"synthetic_index": "passed", "isolated_reader": "passed",
                      "filesystem_and_network_denials": "passed"}))


if __name__ == "__main__":
    main()
