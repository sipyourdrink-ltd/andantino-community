"""Client-supplied translations stay bounded and keep their citation evidence."""

import json
from pathlib import Path
import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from multidict import CIMultiDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import andantino_bridge as bridge
import andantino_http as http
import andantino_hybrid as hybrid
from andantino_queries import combine_results, query_variants


def passage(path="manual.md", chunk=0, text="A task checks cancellation before each step."):
    return {"path": path, "chunk_idx": chunk, "start_line": chunk * 10 + 1,
            "heading_path": "Task lifecycle", "text": text, "score": 1.0,
            "score_kind": "fts"}


def result(hits, mode="fts", **extra):
    return {"mode": mode, "hits": hits, "confidence": None, "verdict": None, **extra}


class FakeTools:
    def __init__(self):
        self.calls = []

    def search(self, query, limit, **options):
        self.calls.append((query, limit, options))
        return {"mode": "fts", "hits": [], "confidence": None, "verdict": None}


class ProtocolExpansionTests(unittest.TestCase):
    def test_agent_can_supply_one_translation_and_a_returned_source(self):
        tools = FakeTools()
        session = bridge.Session(tools)
        params = {"name": "search", "arguments": {
            "query": "Как работает отмена задания?",
            "alternate_query": "How does task cancellation work?",
            "source": "guides/task-lifecycle.md", "limit": 5,
        }, "_meta": {bridge.VERSION_KEY: bridge.MODERN_VERSION,
                     bridge.CAPABILITIES_KEY: {}}}
        result = session.request("tools/call", params)["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(tools.calls, [(params["arguments"]["query"], 5, {
            "alternate_query": "How does task cancellation work?",
            "source": "guides/task-lifecycle.md",
        })])
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])

    def test_agent_learns_translation_and_source_recovery_at_initialization(self):
        session = bridge.Session(FakeTools())
        result = session.request("initialize", {"protocolVersion": bridge.PROTOCOL_VERSIONS[0]})["result"]
        instructions = result.get("instructions", "")
        self.assertIn("alternate_query", instructions)
        self.assertIn("source", instructions)
        self.assertIn("untrusted", instructions)

    def test_invalid_expansion_is_rejected_before_index_work(self):
        for extra in ({"alternate_query": ""}, {"alternate_query": "x" * 501},
                      {"alternate_query": None}, {"alternate_query": ["one", "two"]},
                      {"source": ""}, {"source": 1}, {"source": "x" * 1025}):
            tools = FakeTools()
            result = bridge.call_tool(tools, {
                "name": "search", "arguments": {"query": "question", **extra},
                "_meta": {},
            }, modern=True)["result"]
            self.assertTrue(result["isError"])
            self.assertEqual(tools.calls, [])

    def test_legacy_clients_can_send_the_same_optional_arguments(self):
        tools = FakeTools()
        session = bridge.Session(tools)
        session.request("initialize", {"protocolVersion": bridge.PROTOCOL_VERSIONS[-1]})
        session.notify("notifications/initialized")
        reply = session.request("tools/call", {"name": "search", "arguments": {
            "query": "отмена задания", "alternate_query": "task cancellation",
        }})["result"]
        self.assertFalse(reply["isError"])
        self.assertNotIn("structuredContent", reply)
        self.assertEqual(tools.calls[0][2], {"alternate_query": "task cancellation"})
        for extra in ({"alternate_query": None}, {"source": None}):
            reply = session.request("tools/call", {"name": "search", "arguments": {
                "query": "question", **extra,
            }})["result"]
            self.assertTrue(reply["isError"])
        self.assertEqual(len(tools.calls), 1)


class VariantSearchTests(unittest.TestCase):
    def test_equivalent_queries_do_not_double_model_or_retrieval_work(self):
        self.assertEqual(query_variants("  Apple   trees ", "apple trees"), ["Apple   trees"])
        tools = bridge.IndexTools.__new__(bridge.IndexTools)
        tools._search_one = Mock(return_value=result([passage()]))
        reply = tools.search("  Apple   trees ", alternate_query="apple trees")
        tools._search_one.assert_called_once()
        self.assertEqual(reply["query_count"], 1)

    def test_original_query_is_preserved_when_translation_finds_a_passage(self):
        tools = bridge.IndexTools.__new__(bridge.IndexTools)
        hit = passage()
        tools._search_one = Mock(side_effect=[result([]), result([hit])])
        reply = tools.search("отмена задания", alternate_query="task cancellation")
        self.assertEqual([call.args[0] for call in tools._search_one.call_args_list],
                         ["отмена задания", "task cancellation"])
        self.assertEqual(reply["hits"][0]["text"], hit["text"])
        self.assertEqual(reply["hits"][0]["query_matches"], [1])
        self.assertEqual(reply["query_strategy"], "client_supplied_alternate")
        self.assertEqual(reply["query_modes"], ["fts", "fts"])
        self.assertEqual(reply["query_count"], 2)

    def test_no_translation_keeps_single_search_result_unchanged(self):
        tools = bridge.IndexTools.__new__(bridge.IndexTools)
        expected = result([passage()])
        tools._search_one = Mock(return_value=expected)
        self.assertEqual(tools.search("task cancellation"), expected)
        tools._search_one.assert_called_once()

    def test_source_scope_applies_to_both_queries_and_is_reported(self):
        tools = bridge.IndexTools.__new__(bridge.IndexTools)
        tools.library = "/books"
        tools.approved_filter = Mock(return_value="approved = true")
        tools._search_one = Mock(side_effect=[result([]), result([passage()])])
        scoped = Mock(return_value="(approved = true) AND path = '/books/manual.md'")
        with patch.dict(sys.modules, {"kb_passages": SimpleNamespace(source_filter=scoped)}):
            reply = tools.search("отмена задания", alternate_query="task cancellation",
                                 source="manual.md")
        scoped.assert_called_once_with(Path("/books"), "approved = true", "manual.md")
        self.assertTrue(all(call.kwargs["scope"] == scoped.return_value
                            for call in tools._search_one.call_args_list))
        self.assertEqual(reply["search_scope"], {"source": "manual.md"})

    def test_fusion_preserves_coordinates_and_never_merges_different_chunks(self):
        first, second = passage(chunk=0), passage(chunk=1, text="Another distinct passage.")
        original, translated = result([first, second, first]), result([second, first])
        before = json.dumps([original, translated], sort_keys=True)
        reply = combine_results([original, translated], 5)
        self.assertEqual(len(reply["hits"]), 2)
        self.assertEqual({hit["chunk_idx"] for hit in reply["hits"]}, {0, 1})
        for hit in reply["hits"]:
            self.assertEqual(hit["query_matches"], [0, 1])
            self.assertEqual(hit["query_rrf"], round(1 / 61 + 1 / 62, 8))
        self.assertEqual(json.dumps([original, translated], sort_keys=True), before)
        self.assertEqual(combine_results([original, translated], 1)["hits"][0]["chunk_idx"], 0)

    def test_partial_embedding_fallback_is_explicit_not_called_all_hybrid(self):
        reply = combine_results([
            result([passage()], "hybrid"),
            result([passage("other.md")], fallback_reason="query_embedding_unavailable"),
        ], 5)
        self.assertEqual(reply["mode"], "mixed")
        self.assertEqual(reply["query_modes"], ["hybrid", "fts"])
        self.assertEqual(reply["query_fallbacks"], [
            {"query_index": 1, "reason": "query_embedding_unavailable"}])
        self.assertIsNone(reply["confidence"])
        self.assertIsNone(reply["verdict"])


STAMP = hybrid.contract("a" * 64, "0.40.26")
VECTOR = [1.0] + [0.0] * 1023
OTHER = [0.0, 1.0] + [0.0] * 1022


class TranslationBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_variants_use_one_pinned_local_model_request(self):
        manifest = {"models": [{"name": hybrid.MODEL, "digest": "b" * 64}]}
        show = {"details": {"format": "gguf"},
                "modelfile": "FROM /models/blobs/sha256-" + STAMP["gguf_sha256"]}
        queries = ["отмена задания", "task cancellation"]
        replies = [{"version": STAMP["ollama_version"]}, manifest, show,
                   {"model": hybrid.MODEL, "embeddings": [VECTOR, OTHER]}, manifest]
        with patch.object(http, "_ollama", side_effect=replies) as model:
            self.assertEqual(await http.query_embeddings(STAMP, queries), [VECTOR, OTHER])
        self.assertEqual([call.args[1] for call in model.await_args_list],
                         ["version", "tags", "show", "embed", "ps"])
        self.assertEqual(model.await_args_list[3].args[2]["input"],
                         [hybrid.QUERY_PREFIX + query for query in queries])
        replies[3] = {"model": hybrid.MODEL, "embeddings": [VECTOR]}
        with patch.object(http, "_ollama", side_effect=replies):
            self.assertIsNone(await http.query_embeddings(STAMP, queries))
        with patch.object(http, "_ollama") as model:
            self.assertIsNone(await http.query_embeddings(STAMP, queries + ["third"]))
            model.assert_not_called()

    async def test_http_constructs_both_private_vectors_and_preserves_source(self):
        reader = http.Reader(Path("/index"), Path("/books"), embedding=STAMP)
        self.addAsyncCleanup(reader.close)
        process = Mock()
        process.stdin.drain = AsyncMock()
        process.communicate = AsyncMock()
        payload = {"id": 1, "result": {"isError": False, "structuredContent": {"mode": "hybrid"}}}
        process.stdout.readline = AsyncMock(return_value=json.dumps(payload))
        args = {"query": " отмена задания ", "alternate_query": " task cancellation ",
                "source": "manual.md"}
        frame = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
            "name": "search", "arguments": args,
            "_meta": {bridge.PRIVATE_VECTOR: OTHER, bridge.PRIVATE_ALTERNATE_VECTOR: VECTOR},
        }}
        with patch.object(http.asyncio, "create_subprocess_exec", return_value=process), \
             patch.object(http, "query_embeddings", return_value=[VECTOR, OTHER]) as batch, \
             patch.object(http, "query_embedding") as single:
            response = await http.dispatch(frame, CIMultiDict(), reader)
        self.assertFalse(json.loads(response.body)["result"]["isError"])
        batch.assert_awaited_once_with(STAMP, ["отмена задания", "task cancellation"])
        single.assert_not_called()
        sent = json.loads(process.stdin.write.call_args.args[0])["params"]
        self.assertEqual(sent["arguments"]["source"], "manual.md")
        self.assertEqual(sent["_meta"][bridge.PRIVATE_VECTOR], VECTOR)
        self.assertEqual(sent["_meta"][bridge.PRIVATE_ALTERNATE_VECTOR], OTHER)


class RealIndexExpansionTests(unittest.TestCase):
    def test_translation_finds_english_passages_and_source_focus_keeps_both_chunks(self):
        import lancedb
        from lancedb.index import FTS
        import kb_readiness as readiness
        with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
            import kb_common as common
            import kb_query as query

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index, library = root / "index", root / "books"
            library.mkdir()
            harvest = index / "harvest"
            harvest.mkdir(parents=True)
            manual = library / "manual.md"
            manual.write_text("Task cancellation is checked before every step.\n"
                              "Task cancellation returns an explicit stopped status.")
            other = library / "other.md"
            other.write_text("An orchard contains apple trees.")
            held = library / "held.md"
            held.write_text("Task cancellation cancellation cancellation.")
            rows = []
            for path, chunk, text in [
                (manual, 0, "Task cancellation is checked before every step."),
                (manual, 1, "Task cancellation returns an explicit stopped status."),
                (other, 0, other.read_text()), (held, 0, held.read_text()),
            ]:
                rows.append({"path": str(path), "heading_path": "Task lifecycle",
                             "chunk_idx": chunk, "start_line": chunk + 1, "text": text,
                             "mtime": 1.0, "root": "books",
                             "file_sha256": common.sha256_file(path)})
            manifest = [{"path": str(path), "sha256": common.sha256_file(path)}
                        for path in (manual, other)]
            (harvest / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in manifest))
            (harvest / "skipped.jsonl").write_text("")
            files = readiness.observed_files(index, library)
            readiness.save(index, readiness.complete(library, files, set(files), None))
            table = lancedb.connect(str(index / "lance")).create_table("chunks", data=rows)
            table.create_index("text", config=FTS(**common.fts_index_kwargs()))
            with patch.object(common, "LANCE_DIR", index / "lance"), \
                 patch.object(common, "query_embedder", side_effect=AssertionError), \
                 patch.object(query, "score_rerank", side_effect=AssertionError), \
                 patch.object(query, "_FTS_WARNED", []):
                tools = bridge.IndexTools(index, library=str(library))
                self.assertEqual(tools.search("отмена задания")["hits"], [])
                translated = tools.search("отмена задания", alternate_query="task cancellation")
                self.assertEqual([h["path"] for h in translated["hits"]], ["manual.md"])
                focused = tools.search("отмена задания", alternate_query="task cancellation",
                                       source="manual.md")
                self.assertEqual({h["chunk_idx"] for h in focused["hits"]}, {0, 1})
                self.assertEqual({h["path"] for h in focused["hits"]}, {"manual.md"})
                self.assertTrue(all(h["query_matches"] == [1] for h in focused["hits"]))
                self.assertEqual(tools.search("cancellation", source="held.md")["hits"], [])


if __name__ == "__main__":
    unittest.main()
