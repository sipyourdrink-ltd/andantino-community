"""No model, Internet or remote compute needed for these synthetic vectors."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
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
OTHER = [0.0, 1.0] + [0.0] * 1022


class ContractTests(unittest.TestCase):
    def test_strict_stamp_and_schema(self):
        self.assertEqual(hybrid.QUERY_PREFIX, f"Instruct: {common.Embedder.QUERY_TASK}\nQuery: ")
        for digest, version in [("tag", "0.40.26"), ("b" * 64, "latest"), (None, None)]:
            with self.assertRaises(ValueError):
                hybrid.contract(digest, version)
        with tempfile.TemporaryDirectory() as folder:
            index = Path(folder)
            table = SimpleNamespace(schema=pa.schema({"vector": pa.list_(pa.float32(), 1024)}))
            stamp = index / "hybrid.json"
            self.assertFalse(hybrid.index_matches(index, table, STAMP))
            for change in [
                {"gguf_sha256": "b" * 64}, {"ollama_version": "0.0.1"}, {"dimensions": 512},
                {"normalization": "none"}, {"query_prefix": ""}, {"document_prefix": "title"},
                {"truncate": 0}, {"num_ctx": 4096}, {"version": True},
            ]:
                stamp.write_text(json.dumps(STAMP | change))
                self.assertFalse(hybrid.index_matches(index, table, STAMP))
            stamp.write_text(json.dumps(STAMP))
            self.assertTrue(hybrid.index_matches(index, table, STAMP))
            table.schema = pa.schema({"vector": pa.list_(pa.float32(), 512)})
            self.assertFalse(hybrid.index_matches(index, table, STAMP))

    def test_vector_shape_and_unit_length(self):
        for bad in [None, [], VECTOR[1:], VECTOR + [0], [0] * 1024, [0.1] * 1024,
                    *([value] + VECTOR[1:] for value in (True, "1", float("nan"), float("inf")))]:
            with self.assertRaises(ValueError):
                hybrid.validate_vector(bad)
        emb = hybrid.QueryVector("tree", VECTOR)
        self.assertEqual(emb.encode(["tree"], kind="query"), [VECTOR])
        for text, kind in [("another", "query"), ("tree", "document")]:
            with self.assertRaises(ValueError):
                emb.encode([text], kind=kind)


class SidecarTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_model_identity_before_and_after_query(self):
        manifest = {"models": [{"name": hybrid.MODEL, "digest": "b" * 64}]}
        show = {"details": {"format": "gguf"},
                "modelfile": "# generated\nFROM /models/blobs/sha256-" + STAMP["gguf_sha256"]}
        success = [{"version": STAMP["ollama_version"]}, manifest, show,
                   {"model": hybrid.MODEL, "embeddings": [VECTOR]}, manifest]
        with patch.object(http, "_ollama", side_effect=success) as sidecar:
            self.assertEqual(await http.query_embedding(STAMP, "orchard"), VECTOR)
            self.assertEqual([c.args[1] for c in sidecar.await_args_list],
                             ["version", "tags", "show", "embed", "ps"])
            body = sidecar.await_args_list[3].args[2]
            self.assertEqual(body["input"], [STAMP["query_prefix"] + "orchard"])
            self.assertEqual(body["options"], {"num_ctx": 8192, "num_gpu": 0, "num_batch": 128})
            self.assertEqual(body["keep_alive"], "120s")
            self.assertFalse(body["truncate"])
            batch = hybrid.embed_request(["unmodified", "passages"])
            self.assertEqual(batch["input"], ["unmodified", "passages"])
            self.assertEqual(batch["options"], {"num_ctx": 8192})
        for position, bad in [
            (0, TimeoutError()), (0, {"version": "0.0.1"}),
            (2, show | {"modelfile": "FROM /models/blobs/sha256-" + "c" * 64}),
            (2, show | {"remote_host": "example.test"}),
            (3, {"model": hybrid.MODEL, "embeddings": [[0] * 1024]}),
            (4, {"models": [{"name": hybrid.MODEL, "digest": "d" * 64}]}),
        ]:
            replies = success.copy()
            replies[position] = bad
            with patch.object(http, "_ollama", side_effect=replies) as sidecar:
                self.assertIsNone(await http.query_embedding(STAMP, "orchard"))
                if position < 3:
                    self.assertLess(sidecar.await_count, 4)

    async def test_cold_embedding_has_a_separate_budget_from_worker_retrieval(self):
        reader = http.Reader(Path("/index"), Path("/library"), embedding=STAMP)
        self.addAsyncCleanup(reader.close)
        process = Mock()
        process.stdin.drain = AsyncMock()
        process.communicate = AsyncMock()
        reply = {"id": 1, "result": {"isError": False, "structuredContent": {"mode": "hybrid"}}}
        process.stdout.readline = AsyncMock(return_value=json.dumps(reply))
        manifest = {"models": [{"name": hybrid.MODEL, "digest": "b" * 64}]}
        show = {"details": {"format": "gguf"},
                "modelfile": "FROM /models/blobs/sha256-" + STAMP["gguf_sha256"]}
        replies = [{"version": STAMP["ollama_version"]}, manifest, show,
                   {"model": hybrid.MODEL, "embeddings": [VECTOR]}, manifest]
        deadlines = []
        timeout = asyncio.timeout

        def track_timeout(seconds):
            deadlines.append(seconds)
            return timeout(seconds)

        message = {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                   "params": {"name": "search", "arguments": {"query": "orchard"}}}
        with patch.object(http.asyncio, "create_subprocess_exec", return_value=process), \
             patch.object(http.asyncio, "timeout", side_effect=track_timeout), \
             patch.object(http, "_ollama", side_effect=replies):
            response = await http.dispatch(message, CIMultiDict(), reader)
        self.assertEqual(response.status, 200)
        self.assertFalse(json.loads(response.body)["result"]["isError"])
        self.assertEqual(deadlines, [91, 90, 30, 60, 30])

    async def test_only_the_parent_can_supply_an_embedding(self):
        reader = http.Reader(Path("/index"), Path("/library"), embedding=STAMP)
        replies = [{"id": 1, "result": {"isError": False, "structuredContent": {"mode": mode}}}
                   for mode in ("hybrid", "hybrid", "fts", "fts")]
        process = Mock()
        process.stdout.readline = AsyncMock(side_effect=[json.dumps(row) for row in replies])
        process.stdin.drain = AsyncMock()
        process.communicate = AsyncMock()
        with patch.object(http.asyncio, "create_subprocess_exec", return_value=process), \
             patch.object(http, "query_embedding", return_value=VECTOR) as embed:
            try:
                message = {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                           "params": {"name": "search", "arguments": {"query": " orchard "},
                                      "_meta": {bridge.PRIVATE_VECTOR: OTHER}}}
                await http.dispatch(message, CIMultiDict(), reader)
                embed.assert_awaited_once_with(STAMP, "orchard")
                sent = [json.loads(c.args[0])["params"] for c in process.stdin.write.call_args_list]
                self.assertEqual([p["name"] for p in sent], ["status", "search"])
                self.assertEqual(sent[1]["_meta"][bridge.PRIVATE_VECTOR], VECTOR)
                message["params"]["arguments"]["vector"] = OTHER
                await http.dispatch(message, CIMultiDict(), reader)
                self.assertEqual(process.stdin.write.call_count, 2)
                await reader.call("status", {})
                await reader.call("search", {"query": "apple"})
                self.assertEqual(embed.await_count, 1)
                frame = json.loads(process.stdin.write.call_args.args[0])["params"]
                self.assertNotIn(bridge.PRIVATE_VECTOR, frame["_meta"])
            finally:
                await reader.close()


class HybridIndexTests(unittest.TestCase):
    def test_fusion_and_fallback_filter_both_legs_by_the_approved_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index, library = root / "index", root / "books"
            library.mkdir()
            harvest = index / "harvest"
            harvest.mkdir(parents=True)
            rows = []
            for name, text, vector in [
                ("lexical.md", "orchard trees", OTHER),
                ("semantic.md", "fruit garden", VECTOR),
                ("unapproved.md", "orchard orchard orchard", VECTOR),
            ]:
                path = library / name
                path.write_text(text)
                rows.append({"path": str(path), "heading_path": "Example", "chunk_idx": 0,
                             "start_line": 1, "text": text, "mtime": 1.0, "root": "books",
                             "file_sha256": common.sha256_file(path), "vector": vector})
            manifest = [{"path": r["path"], "sha256": r["file_sha256"]} for r in rows[:2]]
            (harvest / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in manifest))
            (harvest / "skipped.jsonl").write_text("")
            files = readiness.observed_files(index, library)
            readiness.save(index, readiness.complete(library, files, set(files), None))
            stamp = index / "hybrid.json"
            stamp.write_text(json.dumps(STAMP))
            database = lancedb.connect(str(index / "lance"))
            schema = pa.Table.from_pylist(rows).schema
            schema = schema.set(schema.get_field_index("vector"),
                                pa.field("vector", pa.list_(pa.float32(), 1024)))
            table = database.create_table("chunks", data=rows, schema=schema)
            table.create_index("text", config=FTS(**common.fts_index_kwargs()))
            with patch.object(common, "LANCE_DIR", index / "lance"), \
                 patch.object(common, "query_embedder", side_effect=AssertionError) as embedder, \
                 patch.object(query, "score_rerank", side_effect=AssertionError) as rerank, \
                 patch.object(query, "_FTS_WARNED", []):
                tools = bridge.IndexTools(index, library=str(library), hybrid=STAMP)
                self.assertEqual(tools.status(), {"mode": "hybrid", "read_only": True, "chunks": 2})
                frame = {"name": "search", "arguments": {"query": "orchard"},
                         "_meta": {bridge.VERSION_KEY: bridge.MODERN_VERSION,
                                   bridge.CAPABILITIES_KEY: {}, bridge.PRIVATE_VECTOR: VECTOR}}
                reply = bridge.Session(tools).request("tools/call", frame)
                result = reply["result"]["structuredContent"]
                self.assertEqual(result, json.loads(reply["result"]["content"][0]["text"]))
                self.assertEqual(result["mode"], "hybrid")
                self.assertEqual({h["path"] for h in result["hits"]}, {"semantic.md", "lexical.md"})
                for hit in result["hits"]:
                    self.assertGreater(hit["rrf"], 0)
                    self.assertNotIn("vector", hit)
                semantic_only = tools.search("zyxyonomastics", query_vector=VECTOR)
                self.assertEqual(semantic_only["mode"], "hybrid")
                self.assertEqual(semantic_only["hits"][0]["path"], "semantic.md")
                for vector in (None, [0] * 1024):
                    result = tools.search("orchard", query_vector=vector)
                    self.assertEqual(result["mode"], "fts")
                    self.assertIn("fallback_reason", result)
                    self.assertEqual([h["path"] for h in result["hits"]], ["lexical.md"])
                stamp.write_text(json.dumps(STAMP | {"gguf_sha256": "c" * 64}))
                self.assertEqual(tools.status()["mode"], "fts")
                with patch.object(query, "_dense_leg", side_effect=AssertionError) as dense:
                    fallback = tools.search("orchard", query_vector=VECTOR)
                    dense.assert_not_called()
                    self.assertEqual(fallback["mode"], "fts")
                    self.assertEqual(fallback["fallback_reason"], "hybrid_index_unavailable")
                embedder.assert_not_called()
                rerank.assert_not_called()
                stamp.write_text(json.dumps(STAMP))
                (index / "library-readiness.json").unlink()
                with self.assertRaises(ValueError):
                    tools.search("orchard", query_vector=VECTOR)

    def test_missing_and_invalid_document_vectors_fall_back_to_bm25(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index, library = root / "index", root / "books"
            library.mkdir()
            harvest = index / "harvest"
            harvest.mkdir(parents=True)
            path = library / "orchard.md"
            text = "orchard trees"
            path.write_text(text)
            sha = common.sha256_file(path)
            (harvest / "manifest.jsonl").write_text(json.dumps({"path": str(path), "sha256": sha}) + "\n")
            (harvest / "skipped.jsonl").write_text("")
            files = readiness.observed_files(index, library)
            readiness.save(index, readiness.complete(library, files, set(files), None))
            (index / "hybrid.json").write_text(json.dumps(STAMP))
            database = lancedb.connect(str(index / "lance"))
            row = {"path": str(path), "heading_path": "Example", "chunk_idx": 0,
                   "start_line": 1, "text": text, "mtime": 1.0, "root": "books", "file_sha256": sha}
            schema = pa.Table.from_pylist([row]).schema.append(
                pa.field("vector", pa.list_(pa.float32(), hybrid.DIMENSIONS)))
            for vector in (None, [0.0] * hybrid.DIMENSIONS, [0.5, *VECTOR[1:]]):
                with self.subTest(vector=vector[:1] if vector is not None else None), \
                     patch.object(common, "LANCE_DIR", index / "lance"), \
                     patch.object(query, "_FTS_WARNED", []):
                    data = pa.Table.from_pylist([row | {"vector": vector}], schema=schema)
                    table = database.create_table("chunks", data=data, mode="overwrite", on_bad_vectors="null")
                    table.create_index("text", config=FTS(**common.fts_index_kwargs()))
                    tools = bridge.IndexTools(index, library=str(library), hybrid=STAMP)
                    self.assertEqual(tools.status(), {"mode": "hybrid", "read_only": True, "chunks": 1})
                    result = tools.search("orchard", query_vector=VECTOR)
                    self.assertEqual(result["mode"], "fts")
                    self.assertEqual(result["fallback_reason"], "hybrid_search_unavailable")
                    [hit] = result["hits"]
                    self.assertEqual((hit["path"], hit["score_kind"]), ("orchard.md", "bm25"))
                    self.assertNotIn("rrf", hit)
