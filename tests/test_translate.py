"""Synthetic cache boundaries; no Apple helper, models, network or user cache."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import kb_translate as translate


class TranslationCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="andantino-translation-cache-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cache = self.root / "translate.json"
        self.enterContext(patch.object(translate, "CACHE_DIR", self.root))
        self.enterContext(patch.object(translate, "CACHE_FILE", self.cache))
        self.enterContext(patch.object(translate, "_cache", None))
        self.helper = self.enterContext(patch.object(translate, "helper", return_value=None))
        self.spawn = self.enterContext(patch.object(translate.subprocess, "Popen"))
        self.compile = self.enterContext(patch.object(translate.subprocess, "run"))

    def tearDown(self):
        self.spawn.assert_not_called()
        self.compile.assert_not_called()

    def write_cache(self, value):
        self.cache.write_text(json.dumps(value), encoding="utf-8")
        translate._cache = None

    def test_non_object_json_roots_are_cache_misses(self):
        for value in ([], ["fixture"], None, 17, 2.5, True, "fixture"):
            with self.subTest(kind=type(value).__name__):
                self.write_cache(value)
                self.assertIsNone(translate.start("fixture", "ru", "en").result())
                self.assertEqual(translate._load(), {})

    def test_non_string_entries_do_not_discard_valid_entries(self):
        for value in (None, 17, 2.5, True, False, [], {"text": "fixture"}):
            with self.subTest(kind=type(value).__name__):
                self.write_cache({"ru|en|invalid": value,
                                  "ru|en|valid": "translated fixture"})
                self.helper.reset_mock()
                self.assertIsNone(translate.start("invalid", "ru", "en").result())
                self.assertNotIn("ru|en|invalid", translate._load())
                self.assertEqual(translate.start("valid", "ru", "en").result(),
                                 "translated fixture")
                self.helper.assert_called_once_with()

    def test_valid_and_empty_string_entries_remain_reusable(self):
        self.write_cache({"ru|en|fixture query": "translated fixture",
                          "ru|en|unchanged": ""})
        self.assertEqual(translate.start(" fixture  query\n", "ru", "en").result(),
                         "translated fixture")
        self.assertIsNone(translate.start("unchanged", "ru", "en").result())
        self.helper.assert_not_called()

    def test_missing_and_invalid_json_remain_cache_misses(self):
        self.assertIsNone(translate.start("fixture", "ru", "en").result())
        self.cache.write_text('{"unfinished":', encoding="utf-8")
        translate._cache = None
        self.assertIsNone(translate.start("fixture", "ru", "en").result())

    def test_recovered_cache_can_store_and_reload_strings(self):
        self.write_cache(["wrong root"])
        translate._store("ru", "en", "fixture", "translated fixture")
        translate._cache = None
        self.assertEqual(translate.start("fixture", "ru", "en").result(),
                         "translated fixture")
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")),
                         {"ru|en|fixture": "translated fixture"})
        self.helper.assert_not_called()


if __name__ == "__main__":
    unittest.main()
