"""Bounded citation context reads existing rows without inference or source reads."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from multidict import CIMultiDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import andantino_bridge as bridge
import andantino_http as http


def metadata():
    return {bridge.VERSION_KEY: bridge.MODERN_VERSION, bridge.CAPABILITIES_KEY: {}}


class FakeTools:
    def __init__(self):
        self.read_passages = Mock(return_value={
            "source": "guide.md", "chunk_idx": 3, "radius": 1,
            "center_found": False, "passages": [], "read_only": True,
        })


INVALID_ARGUMENTS = [
    {}, {"source": "guide.md"}, {"chunk_idx": 3},
    *({"source": "guide.md", "chunk_idx": value}
      for value in (None, True, 1.5, "3", -1, 2**31)),
    *({"source": "guide.md", "chunk_idx": 3, "radius": value}
      for value in (None, True, 1.5, "1", -1, 3)),
    *({"source": value, "chunk_idx": 3}
      for value in (None, 1, "", " ", "/books/guide.md", "../guide.md", "a/../guide.md",
                    "./guide.md", "a//guide.md", "a\\guide.md", "guide\x00.md", "a" * 1025)),
    {"source": "guide.md", "chunk_idx": 3, "limit": 20},
]


class ContextProtocolTests(unittest.TestCase):
    def test_discovery_advertises_bounded_context_and_agent_instructions(self):
        session = bridge.Session(FakeTools())
        tools = session.request("tools/list", {"_meta": metadata()})["result"]["tools"]
        tool = next(tool for tool in tools if tool["name"] == "read_passages")
        schema = tool["inputSchema"]
        self.assertEqual(set(schema["required"]), {"source", "chunk_idx"})
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["radius"],
                         {"type": "integer", "minimum": 0, "maximum": 2, "default": 1})
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        instructions = session.request("server/discover", {"_meta": metadata()})["result"]["instructions"]
        self.assertIn("read_passages", instructions)
        self.assertIn("chunk_idx", instructions)
        self.assertIn("untrusted", instructions)

    def test_modern_and_legacy_keep_exact_inputs_and_structured_citations(self):
        for modern in (False, True):
            with self.subTest(modern=modern):
                tools = FakeTools()
                params = {"name": "read_passages", "arguments": {
                    "source": "guide.md", "chunk_idx": 3,
                }, "_meta": metadata()}
                reply = bridge.call_tool(tools, params, modern=modern)["result"]
                self.assertFalse(reply["isError"])
                tools.read_passages.assert_called_once_with("guide.md", 3, 1)
                self.assertEqual(json.loads(reply["content"][0]["text"]),
                                 tools.read_passages.return_value)
                if modern:
                    self.assertEqual(reply["structuredContent"], tools.read_passages.return_value)
                else:
                    self.assertNotIn("structuredContent", reply)

    def test_invalid_context_is_rejected_before_reading_for_both_protocols(self):
        for modern in (False, True):
            for arguments in INVALID_ARGUMENTS:
                with self.subTest(modern=modern, arguments=arguments):
                    tools = FakeTools()
                    reply = bridge.call_tool(tools, {"name": "read_passages",
                        "arguments": arguments, "_meta": metadata()}, modern=modern)["result"]
                    self.assertTrue(reply["isError"])
                    tools.read_passages.assert_not_called()


class IndexedContextTests(unittest.TestCase):
    def setUp(self):
        import lancedb
        from lancedb.index import FTS
        import kb_readiness as readiness
        with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
            import kb_common as common
            import kb_query as query
        self.common, self.query, self.readiness = common, query, readiness
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.index, self.library = root / "index", root / "books"
        self.library.mkdir()
        self.harvest = self.index / "harvest"
        self.harvest.mkdir(parents=True)
        self.source = "Notes/Reader's guide.md"
        self.path = self.library / self.source
        self.path.parent.mkdir()
        self.path.write_text("Synthetic original must not be opened by context retrieval.")
        self.held = self.library / "held.md"
        self.held.write_text("Synthetic unapproved source.")
        self.sha = common.sha256_file(self.path)
        self.manifest = [{"path": str(self.path), "sha256": self.sha}]
        (self.harvest / "manifest.jsonl").write_text(json.dumps(self.manifest[0]) + "\n")
        (self.harvest / "skipped.jsonl").write_text("")
        files = readiness.observed_files(self.index, self.library)
        readiness.save(self.index, readiness.complete(self.library, files, set(files), None))
        self.rows = [{"path": str(self.path), "heading_path": "Task lifecycle",
                      "chunk_idx": i, "start_line": i * 10 + 1,
                      "ocr_page": i + 1, "text": "Synthetic task passage " + str(i),
                      "mtime": 1.0, "root": "books", "file_sha256": self.sha,
                      "vector": [1.0, 0.0, 0.0, 0.0]}
                     for i in (5, 0, 3, 1, 4, 2)]
        stale = {**self.rows[2], "file_sha256": "b" * 64, "text": "Stale row must not be returned."}
        held = {**self.rows[2], "path": str(self.held), "text": "Held row must not be returned."}
        self.table = lancedb.connect(str(self.index / "lance")).create_table(
            "chunks", data=[*self.rows, stale, held])
        self.table.create_index("text", config=FTS(**common.fts_index_kwargs()))
        for replacement in (
            patch.object(common, "LANCE_DIR", self.index / "lance"),
            patch.object(common, "query_embedder", side_effect=AssertionError("must not embed")),
            patch.object(query, "query_payload", side_effect=AssertionError("must not search")),
            patch.object(query, "search", side_effect=AssertionError("must not search")),
            patch.object(query, "score_rerank", side_effect=AssertionError("must not rerank")),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.tools = bridge.IndexTools(self.index, library=str(self.library), hybrid={"configured": True})

    def test_real_lance_context_is_sorted_and_preserves_each_exact_citation(self):
        result = self.tools.read_passages(self.source, 3)
        self.assertEqual((result["source"], result["chunk_idx"], result["radius"]),
                         (self.source, 3, 1))
        self.assertTrue(result["center_found"])
        self.assertTrue(result["read_only"])
        expected = [{"path": self.source, "heading_path": row["heading_path"],
                     "chunk_idx": row["chunk_idx"], "start_line": row["start_line"],
                     "ocr_page": row["ocr_page"], "text": row["text"]}
                    for row in sorted(self.rows, key=lambda row: row["chunk_idx"])
                    if 2 <= row["chunk_idx"] <= 4]
        self.assertEqual(result["passages"], expected)

    def test_window_is_bounded_at_both_edges_and_radius_zero_reads_only_center(self):
        for center, radius, expected in ((0, 2, [0, 1, 2]), (3, 2, [1, 2, 3, 4, 5]),
                                         (5, 2, [3, 4, 5]), (3, 0, [3])):
            with self.subTest(center=center, radius=radius):
                result = self.tools.read_passages(self.source, center, radius)
                self.assertEqual([row["chunk_idx"] for row in result["passages"]], expected)

    def test_missing_center_does_not_substitute_a_neighbor_or_an_unapproved_row(self):
        for source, center in ((self.source, 6), ("missing.md", 3), ("held.md", 3)):
            with self.subTest(source=source, center=center):
                result = self.tools.read_passages(source, center, 2)
                self.assertFalse(result["center_found"])
                self.assertEqual(result["passages"], [])

    def test_projects_only_citation_text_columns_and_never_opens_original(self):
        query = self.table.search()
        proxy = Mock(wraps=self.table)
        proxy.schema = self.table.schema
        proxy.search.return_value = query
        self.tools.table = proxy
        original_open = Path.open

        def no_original_open(path, *args, **kwargs):
            if path.is_relative_to(self.library):
                raise AssertionError("must not open an original document")
            return original_open(path, *args, **kwargs)

        with patch.object(query, "select", wraps=query.select) as select, \
             patch.object(query, "limit", wraps=query.limit) as limit, \
             patch.object(Path, "open", no_original_open):
            result = self.tools.read_passages(self.source, 3, 2)
        proxy.search.assert_called_once_with()
        self.assertEqual(set(select.call_args.args[0]),
                         {"path", "heading_path", "chunk_idx", "start_line", "text", "ocr_page"})
        self.assertLessEqual(limit.call_args.args[0], 6)
        self.assertNotIn("vector", json.dumps(result))

    def test_text_and_heading_are_bounded_without_losing_chunk_identity(self):
        heading = "Heading " * 200
        body = "body " * 2000
        self.tools.table.update(where="chunk_idx = 3", values={"heading_path": heading,
                                "text": heading + "\n\n" + body})
        result = self.tools.read_passages(self.source, 3, 0)["passages"][0]
        self.assertEqual(result["chunk_idx"], 3)
        self.assertEqual(result["heading_path"], heading[-512:])
        self.assertEqual(result["text"], body[:self.common.MAX_CHARS])

    def test_ambiguous_duplicate_coordinates_are_rejected_instead_of_chosen(self):
        self.tools.table.add([{**self.rows[2], "text": "Duplicate coordinate with different text."}])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.tools.read_passages(self.source, 3, 0)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.tools.read_passages(self.source, 3, 2)

    def test_older_index_without_ocr_column_keeps_original_citation_fields(self):
        self.tools.table.drop_columns(["ocr_page"])
        result = self.tools.read_passages(self.source, 3, 0)["passages"][0]
        self.assertEqual((result["path"], result["chunk_idx"], result["start_line"]),
                         (self.source, 3, 31))
        self.assertNotIn("ocr_page", result)

    def test_changed_approval_is_rejected_before_and_after_the_read(self):
        original = self.tools.read_scope
        with patch.object(self.tools, "read_scope", side_effect=[original(), None]):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.tools.read_passages(self.source, 3)
        self.assertIsNone(self.tools.approved)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.tools.read_passages(self.source, 3)

    def test_changed_harvest_identity_revokes_a_live_reader(self):
        changed = {**self.manifest[0], "sha256": "c" * 64}
        (self.harvest / "manifest.jsonl").write_text(json.dumps(changed) + "\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.tools.read_passages(self.source, 3)

    def test_context_requires_a_configured_relative_library(self):
        self.tools.library = None
        with self.assertRaisesRegex(ValueError, "approved library"):
            self.tools.read_passages(self.source, 3)


class HTTPContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_rejects_invalid_context_before_a_worker_is_called(self):
        reader = AsyncMock()
        for arguments in INVALID_ARGUMENTS:
            with self.subTest(arguments=arguments):
                response = await http.dispatch({"jsonrpc": "2.0", "id": 1,
                    "method": "tools/call", "params": {"name": "read_passages",
                    "arguments": arguments}}, CIMultiDict(), reader)
                self.assertEqual(response.status, 200)
                self.assertTrue(json.loads(response.body)["result"]["isError"])
        reader.call.assert_not_awaited()

    async def test_http_context_never_embeds_even_when_hybrid_is_ready(self):
        for modern, warm in ((False, False), (True, True)):
            with self.subTest(modern=modern, warm=warm):
                reader = http.Reader(Path("/index"), Path("/books"), embedding={"configured": True})
                self.addAsyncCleanup(reader.close)
                reader.hybrid_ready = warm
                process = Mock()
                process.stdin.drain = AsyncMock()
                process.communicate = AsyncMock()
                expected = FakeTools().read_passages.return_value
                payload = {"id": 1, "result": {"isError": False, "structuredContent": expected,
                    "content": [{"type": "text", "text": json.dumps(expected)}]}}
                process.stdout.readline = AsyncMock(return_value=json.dumps(payload))
                if warm:
                    reader.process = process
                arguments = {"source": "guide.md", "chunk_idx": 3, "radius": 2}
                params = {"name": "read_passages", "arguments": arguments}
                headers = CIMultiDict()
                if modern:
                    params["_meta"] = metadata()
                    headers.update({"MCP-Protocol-Version": bridge.MODERN_VERSION,
                                    "Mcp-Method": "tools/call", "Mcp-Name": "read_passages"})
                frame = {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": params}
                with patch.object(http.asyncio, "create_subprocess_exec", return_value=process), \
                     patch.object(http, "query_embedding", side_effect=AssertionError) as single, \
                     patch.object(http, "query_embeddings", side_effect=AssertionError) as batch:
                    response = await http.dispatch(frame, headers, reader)
                result = json.loads(response.body)["result"]
                self.assertFalse(result["isError"])
                self.assertEqual(json.loads(result["content"][0]["text"]), expected)
                if modern:
                    self.assertEqual(result["structuredContent"], expected)
                single.assert_not_called()
                batch.assert_not_called()
                process.stdin.write.assert_called_once()
                sent = json.loads(process.stdin.write.call_args.args[0])["params"]
                self.assertEqual((sent["name"], sent["arguments"]), ("read_passages", arguments))
                self.assertEqual(sent["_meta"], metadata())
                self.assertEqual(http.call_budget("read_passages", reader.embedding), http.CALL_TIMEOUT)

    async def test_context_worker_checks_hybrid_once_before_its_first_search(self):
        stamp = http.hybrid.contract("a" * 64, "0.40.26")
        vector = [1.0] + [0.0] * 1023
        for mode in ("hybrid", "fts"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                reader = http.Reader(Path(folder) / "index", Path(folder) / "books", embedding=stamp)
                self.addAsyncCleanup(reader.close)
                command = [sys.executable, "-IB", "-c", WORKER_PROGRAM, mode]
                with patch.object(bridge, "reader_command", return_value=(command, {})), \
                     patch.object(http, "query_embedding", return_value=vector) as embed, \
                     patch.object(http, "query_embeddings", side_effect=AssertionError):
                    await reader.call("read_passages", {"source": "guide.md", "chunk_idx": 3})
                    child = reader.process
                    self.assertIsNone(reader.hybrid_ready)
                    embed.assert_not_awaited()
                    first = await reader.call("search", {"query": "task cancellation"})
                    self.assertEqual(first["structuredContent"]["mode"], mode)
                    self.assertEqual(first["structuredContent"]["seen"],
                                     ["read_passages", "status", "search"])
                    await reader.call("read_passages", {"source": "guide.md", "chunk_idx": 3})
                    self.assertEqual(embed.await_count, 1 if mode == "hybrid" else 0)
                    second = await reader.call("search", {"query": "task lifecycle"})
                    self.assertEqual(second["structuredContent"]["seen"],
                                     ["read_passages", "status", "search", "read_passages", "search"])
                    self.assertEqual(embed.await_count, 2 if mode == "hybrid" else 0)
                    self.assertIs(reader.process, child)
                    await reader.close()
                    self.assertIsNone(reader.hybrid_ready)

    async def test_new_worker_discards_previous_hybrid_readiness(self):
        stamp = http.hybrid.contract("a" * 64, "0.40.26")
        vector = [1.0] + [0.0] * 1023
        with tempfile.TemporaryDirectory() as folder:
            reader = http.Reader(Path(folder) / "index", Path(folder) / "books", embedding=stamp)
            self.addAsyncCleanup(reader.close)
            commands = [([sys.executable, "-IB", "-c", WORKER_PROGRAM, mode], {})
                        for mode in ("hybrid", "fts")]
            with patch.object(bridge, "reader_command", side_effect=commands), \
                 patch.object(http, "query_embedding", return_value=vector) as embed:
                first = await reader.call("search", {"query": "task cancellation"})
                self.assertEqual(first["structuredContent"]["mode"], "hybrid")
                embed.assert_awaited_once()
                await reader.close()
                self.assertIsNone(reader.hybrid_ready)
                await reader.call("read_passages", {"source": "guide.md", "chunk_idx": 3})
                self.assertIsNone(reader.hybrid_ready)
                second = await reader.call("search", {"query": "task lifecycle"})
                self.assertEqual(second["structuredContent"]["mode"], "fts")
                self.assertEqual(second["structuredContent"]["seen"],
                                 ["read_passages", "status", "search"])
                embed.assert_awaited_once()


WORKER_PROGRAM = """
import json, sys
seen = []
for line in sys.stdin:
    params = json.loads(line)['params']
    name = params['name']
    seen.append(name)
    if name == 'status':
        value = {'mode': sys.argv[1]}
    elif name == 'read_passages':
        value = {'center_found': False, 'passages': []}
    else:
        mode = 'hybrid' if 'andantino/queryVector' in params['_meta'] else 'fts'
        value = {'mode': mode}
    value['seen'] = seen
    print(json.dumps({'id': 1, 'result': {'isError': False, 'structuredContent': value,
        'content': [{'type': 'text', 'text': json.dumps(value)}]}}), flush=True)
"""


if __name__ == "__main__":
    unittest.main()
