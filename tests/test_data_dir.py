"""数据目录：TaskLoot 路径与自动创建测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.storage import default_data_dir_path, get_data_dir, reset_data_dir_cache


class DataDirTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        reset_data_dir_cache()
        self.addCleanup(reset_data_dir_cache)

    @unittest.skipUnless(os.name == "nt", "Windows APPDATA path test")
    def test_default_path_uses_taskloot_appdata(self):
        with mock.patch.dict(os.environ, {"APPDATA": str(self.root)}):
            self.assertEqual(default_data_dir_path(), self.root / "TaskLoot")

    @unittest.skipUnless(os.name == "nt", "Windows APPDATA path test")
    def test_get_data_dir_creates_missing_directory(self):
        target = self.root / "TaskLoot"
        self.assertFalse(target.exists())
        with mock.patch.dict(os.environ, {"APPDATA": str(self.root)}):
            used = get_data_dir()
        self.assertEqual(used, target)
        self.assertTrue(target.is_dir())

    def test_legacy_directories_are_not_read(self):
        for old_name in ("AimLoot", "Adventure"):
            old = self.root / old_name
            old.mkdir()
            (old / "data.json").write_text('{"old": true}', encoding="utf-8")
        target = self.root / "TaskLoot"
        with mock.patch("src.storage.default_data_dir_path", return_value=target):
            used = get_data_dir()
        self.assertEqual(used, target)
        self.assertFalse((target / "data.json").exists())


if __name__ == "__main__":
    unittest.main()
