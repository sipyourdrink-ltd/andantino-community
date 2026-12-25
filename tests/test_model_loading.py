"""Offline bundles load only local model files, even after a cache miss."""

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_common as K
    import kb_query as query


class ModelLoadingTests(unittest.TestCase):
    def setUp(self):
        self.embedder = Mock()
        self.embedder.return_value.get_sentence_embedding_dimension.return_value = 1024
        self.reranker = Mock()
        models = SimpleNamespace(SentenceTransformer=self.embedder, CrossEncoder=self.reranker)
        self.mps = Mock(return_value=False)
        torch = SimpleNamespace(backends=SimpleNamespace(mps=SimpleNamespace(is_available=self.mps)))
        self.enterContext(patch.dict(sys.modules, sentence_transformers=models, torch=torch))
        self.enterContext(patch.object(query, "_CE", []))
        self.enterContext(patch.dict(os.environ, {"HF_HUB_OFFLINE": "0", "TRANSFORMERS_OFFLINE": "0",
                                                  "KB_ST_MODEL": "BAAI/bge-m3"}))

    def test_either_offline_flag_forces_local_embedding(self):
        for key, value in (("HF_HUB_OFFLINE", "1"), ("TRANSFORMERS_OFFLINE", "true")):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                self.embedder.reset_mock()
                self.assertEqual(K.Embedder("sentence-transformers").dim, 1024)
                self.embedder.assert_called_once_with("BAAI/bge-m3", device="cpu", local_files_only=True)

    def test_cpu_embedder_does_not_download_models(self):
        self.embedder.side_effect = FileNotFoundError("model missing")
        with self.assertRaisesRegex(FileNotFoundError, "model missing"):
            K.Embedder("sentence-transformers")
        self.embedder.assert_called_once_with("BAAI/bge-m3", device="cpu", local_files_only=True)

    def test_offline_reranker_cache_miss_never_retries_online(self):
        self.reranker.side_effect = FileNotFoundError("model missing")
        with patch.dict(os.environ, {"TRANSFORMERS_OFFLINE": "yes"}):
            with self.assertRaisesRegex(FileNotFoundError, "model missing"):
                query.reranker()
        self.reranker.assert_called_once_with(query.RERANK_MODEL, device="cpu", max_length=512,
                                              local_files_only=True)
        self.assertFalse(query._CE)

    def test_offline_reranker_reuses_cached_model(self):
        with patch.dict(os.environ, {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}):
            self.assertIs(query.reranker(), self.reranker.return_value)
            self.assertIs(query.reranker(), self.reranker.return_value)
        self.reranker.assert_called_once_with(query.RERANK_MODEL, device="cpu", max_length=512,
                                              local_files_only=True)

    def test_online_developer_can_fetch_missing_models(self):
        self.mps.return_value = True
        self.assertEqual(K.Embedder("sentence-transformers").dim, 1024)
        self.embedder.assert_called_once_with("BAAI/bge-m3", device="mps", local_files_only=False)
        self.mps.return_value = False
        loaded = object()
        self.reranker.side_effect = [FileNotFoundError("model missing"), loaded]
        self.assertIs(query.reranker(), loaded)
        self.assertIs(query.reranker(), loaded)
        self.assertEqual(self.reranker.call_args_list, [
            call(query.RERANK_MODEL, device="cpu", max_length=512, local_files_only=True),
            call(query.RERANK_MODEL, device="cpu", max_length=512),
        ])
