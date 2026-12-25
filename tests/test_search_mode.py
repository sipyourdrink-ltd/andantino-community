"""Explicit FTS keeps source evidence while avoiding query-model work."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import lancedb
from lancedb.index import FTS
from multidict import CIMultiDict
import pyarrow as pa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import andantino_bridge as bridge
import andantino_http as http
import andantino_hybrid as hybrid
import kb_readiness as readiness

with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_common as common
    import kb_query as query

STAMP = hybrid.contract("a" * 64, "0.40.26")
VECTOR = [1.0] + [0.0] * 1023
INVALID_MODES = (None, True, 1, "", "FTS", "vector", "hybrid", [], {})


def metadata():
    return {bridge.VERSION_KEY: bridge.MODERN_VERSION, bridge.CAPABILITIES_KEY: {}}


class SearchModeProtocolTests(unittest.TestCase):
    def test_schema_and_instructions_advertise_explicit_text_search(self):
        tool = next(tool for tool in bridge.TOOLS if tool["name"] == "search")
        mode = tool["inputSchema"]["properties"]["mode"]
        self.assertEqual((mode["type"], mode["enum"], mode["default"]),
                         ("string", ["auto", "fts"], "auto"))
        self.assertIn("mode to fts", bridge.INSTRUCTIONS)
        self.assertIn("query embeddings", tool["description"])

    def test_modern_and_legacy_forward_mode_without_private_vectors(self):
        for modern in (False, True):
            for mode in ("auto", "fts"):
                tools = Mock(hybrid=STAMP)
                tools.search.return_value = {"mode": "fts", "hits": []}
                arguments = {"query": "отмена задания", "alternate_query": "task cancellation",
                             "source": "manual.md", "mode": mode}
                params = {"name": "search", "arguments": arguments, "_meta": {
                    **metadata(), bridge.PRIVATE_VECTOR: VECTOR,
                    bridge.PRIVATE_ALTERNATE_VECTOR: VECTOR,
                }}
                with self.subTest(modern=modern, mode=mode):
                    result = bridge.call_tool(tools, params, modern=modern)["result"]
                    self.assertFalse(result["isError"])
                    options = {k: v for k, v in arguments.items() if k != "query"}
                    if modern and mode == "auto":
                        options.update(query_vector=VECTOR, alternate_vector=VECTOR)
                    tools.search.assert_called_once_with(arguments["query"], 5, **options)

    def test_invalid_mode_is_rejected_before_search_for_both_protocols(self):
        for modern in (False, True):
            for mode in INVALID_MODES:
                tools = Mock()
                with self.subTest(modern=modern, mode=mode):
                    result = bridge.call_tool(tools, {"name": "search", "_meta": metadata(),
                        "arguments": {"query": "task cancellation", "mode": mode}},
                        modern=modern)["result"]
                    self.assertTrue(result["isError"])
                    tools.search.assert_not_called()
        tools = bridge.IndexTools.__new__(bridge.IndexTools)
        for mode in INVALID_MODES:
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "mode"):
                tools.search("task cancellation", mode=mode)


class FullTextIndexTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.index, self.library = root / "index", root / "books"
        self.library.mkdir()
        harvest = self.index / "harvest"
        harvest.mkdir(parents=True)
        manual, other, held = (self.library / name for name in ("manual.md", "other.md", "held.md"))
        manual.write_text("Task cancellation is checked before every step.\n"
                          "Task cancellation returns an explicit stopped status.")
        other.write_text("An orchard contains apple trees.")
        held.write_text("Task cancellation cancellation cancellation.")
        rows = [{"path": str(path), "heading_path": "Task lifecycle", "chunk_idx": chunk,
                 "start_line": chunk + 1, "text": text, "mtime": 1.0, "root": "books",
                 "file_sha256": common.sha256_file(path), "vector": VECTOR}
                for path, chunk, text in [
                    (manual, 0, "Task cancellation is checked before every step."),
                    (manual, 1, "Task cancellation returns an explicit stopped status."),
                    (other, 0, other.read_text()), (held, 0, held.read_text()),
                ]]
        rows.append({**rows[0], "chunk_idx": 99, "file_sha256": "c" * 64,
                     "text": "Task cancellation cancellation cancellation stale content."})
        manifest = [{"path": str(path), "sha256": common.sha256_file(path)}
                    for path in (manual, other)]
        (harvest / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in manifest))
        (harvest / "skipped.jsonl").write_text("")
        files = readiness.observed_files(self.index, self.library)
        readiness.save(self.index, readiness.complete(self.library, files, set(files), None))
        schema = pa.Table.from_pylist(rows).schema
        schema = schema.set(schema.get_field_index("vector"),
                            pa.field("vector", pa.list_(pa.float32(), hybrid.DIMENSIONS)))
        table = lancedb.connect(str(self.index / "lance")).create_table(
            "chunks", data=pa.Table.from_pylist(rows, schema=schema))
        table.create_index("text", config=FTS(**common.fts_index_kwargs()))
        (self.index / "hybrid.json").write_text(json.dumps(STAMP))
        for setting in (patch.object(common, "LANCE_DIR", self.index / "lance"),
                        patch.object(common, "query_embedder", side_effect=AssertionError),
                        patch.object(query, "score_rerank", side_effect=AssertionError),
                        patch.object(query, "_FTS_WARNED", [])):
            setting.start()
            self.addCleanup(setting.stop)
        self.tools = bridge.IndexTools(self.index, library=str(self.library), hybrid=STAMP)
        self.assertEqual(self.tools.status(), {"mode": "hybrid", "read_only": True, "chunks": 3})

    def test_explicit_fts_fuses_variants_and_preserves_source_and_fingerprint_scope(self):
        with patch.object(self.tools, "hybrid_ready", side_effect=AssertionError), \
                patch.object(hybrid, "QueryVector", side_effect=AssertionError):
            result = self.tools.search("отмена задания", alternate_query="task cancellation",
                                       source="manual.md", mode="fts", query_vector=object(),
                                       alternate_vector=object())
            self.assertEqual(result["mode"], "fts")
            self.assertIsNone(result.get("fallback_reason"))
            self.assertNotIn("query_fallbacks", result)
            self.assertEqual(result["query_modes"], ["fts", "fts"])
            self.assertEqual(result["query_count"], 2)
            self.assertEqual(result["search_scope"], {"source": "manual.md"})
            self.assertEqual({(h["path"], h["chunk_idx"], h["start_line"]) for h in result["hits"]},
                             {("manual.md", 0, 1), ("manual.md", 1, 2)})
            self.assertTrue(all(h["query_matches"] == [1] for h in result["hits"]))
            self.assertEqual(self.tools.search("cancellation", source="held.md", mode="fts")["hits"], [])
            single = self.tools.search("task cancellation", alternate_query="TASK CANCELLATION", mode="fts")
            self.assertEqual(single["query_count"], 1)
            self.assertEqual(single["query_modes"], ["fts"])
            self.assertIsNone(single.get("fallback_reason"))

    def test_explicit_fts_still_revokes_changed_approval_after_reading(self):
        with patch.object(self.tools, "read_scope", side_effect=[self.tools.approved, None]):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.tools.search("task cancellation", mode="fts")
        self.assertIsNone(self.tools.approved)


WORKER = """
import json, sys
seen = []
for line in sys.stdin:
    params = json.loads(line)['params']
    seen.append(params['name'])
    mode = sys.argv[1] if params['name'] == 'status' else (
        'hybrid' if 'andantino/queryVector' in params['_meta'] else 'fts')
    value = {'mode': mode, 'seen': seen, 'arguments': params['arguments'],
             'private_keys': [k for k in params['_meta'] if k.startswith('andantino/')]}
    print(json.dumps({'id': 1, 'result': {'isError': False, 'structuredContent': value,
        'content': [{'type': 'text', 'text': json.dumps(value)}]}}), flush=True)
"""


class FullTextHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_mode_never_reaches_a_reader(self):
        reader = AsyncMock()
        for mode in INVALID_MODES:
            response = await http.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "search", "arguments": {"query": "task", "mode": mode}}},
                CIMultiDict(), reader)
            with self.subTest(mode=mode):
                self.assertTrue(json.loads(response.body)["result"]["isError"])
        reader.call.assert_not_awaited()

    async def test_cold_and_warm_fts_skip_every_sidecar_call_and_embedding_budget(self):
        for warm in (None, "hybrid", "fts"):
            with self.subTest(warm=warm), tempfile.TemporaryDirectory() as folder:
                reader = http.Reader(Path(folder) / "index", Path(folder) / "books", embedding=STAMP)
                self.addAsyncCleanup(reader.close)
                command = [sys.executable, "-IB", "-c", WORKER, warm or "hybrid"]
                with patch.object(bridge, "reader_command", return_value=(command, {})), \
                        patch.object(http, "query_embedding", side_effect=AssertionError) as single, \
                        patch.object(http, "query_embeddings", side_effect=AssertionError) as batch, \
                        patch.object(http, "_ollama", side_effect=AssertionError) as sidecar:
                    if warm:
                        await reader.call("status", {})
                    readiness_before = reader.hybrid_ready
                    arguments = {"query": "отмена задания", "alternate_query": "task cancellation",
                                 "source": "manual.md", "mode": "fts"}
                    params = {"name": "search", "arguments": arguments,
                              "_meta": {bridge.PRIVATE_VECTOR: VECTOR,
                                        bridge.PRIVATE_ALTERNATE_VECTOR: VECTOR}}
                    headers = CIMultiDict()
                    if warm == "hybrid":
                        params["_meta"].update(metadata())
                        headers.update({"MCP-Protocol-Version": bridge.MODERN_VERSION,
                                        "Mcp-Method": "tools/call", "Mcp-Name": "search"})
                    deadlines, timeout = [], asyncio.timeout

                    def track(seconds):
                        deadlines.append(seconds)
                        return timeout(seconds)

                    with patch.object(http.asyncio, "timeout", side_effect=track):
                        response = await http.dispatch({"jsonrpc": "2.0", "id": 1,
                            "method": "tools/call", "params": params}, headers, reader)
                    result = json.loads(response.body)["result"]
                    self.assertFalse(result["isError"])
                    value = json.loads(result["content"][0]["text"])
                    self.assertEqual(value["mode"], "fts")
                    self.assertEqual(value["seen"], (["status"] if warm else []) + ["search"])
                    self.assertEqual(value["private_keys"], [])
                    self.assertEqual(value["arguments"], arguments)
                    self.assertEqual(reader.hybrid_ready, readiness_before)
                    self.assertEqual(deadlines, [31, 30, 30])
                    single.assert_not_awaited()
                    batch.assert_not_awaited()
                    sidecar.assert_not_awaited()
                    await reader.close()

    async def test_fts_first_worker_probes_only_when_auto_later_needs_hybrid(self):
        for available in ("hybrid", "fts"):
            with self.subTest(available=available), tempfile.TemporaryDirectory() as folder:
                reader = http.Reader(Path(folder) / "index", Path(folder) / "books", embedding=STAMP)
                self.addAsyncCleanup(reader.close)
                command = [sys.executable, "-IB", "-c", WORKER, available]
                with patch.object(bridge, "reader_command", return_value=(command, {})), \
                        patch.object(http, "query_embedding", return_value=VECTOR) as single, \
                        patch.object(http, "query_embeddings", return_value=[VECTOR, VECTOR]) as batch:
                    first = await reader.call("search", {"query": "task", "mode": "fts"})
                    self.assertEqual(first["structuredContent"]["seen"], ["search"])
                    self.assertIsNone(reader.hybrid_ready)
                    single.assert_not_awaited()
                    child = reader.process
                    auto = await reader.call("search", {"query": "task"})
                    self.assertEqual(auto["structuredContent"]["mode"], available)
                    self.assertEqual(auto["structuredContent"]["seen"], ["search", "status", "search"])
                    await reader.call("search", {"query": "task", "mode": "fts"})
                    paired = await reader.call("search", {"query": "отмена задания", "mode": "auto",
                                                          "alternate_query": "task cancellation"})
                    self.assertEqual(paired["structuredContent"]["mode"], available)
                    self.assertEqual(paired["structuredContent"]["seen"].count("status"), 1)
                    self.assertEqual(single.await_count, int(available == "hybrid"))
                    self.assertEqual(batch.await_count, int(available == "hybrid"))
                    self.assertIs(reader.process, child)
                    await reader.close()
                    self.assertIsNone(reader.hybrid_ready)


if __name__ == "__main__":
    unittest.main()
