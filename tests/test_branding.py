"""品牌常量冒烟测试。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.branding import APP_NAME, APP_NAME_ZH, TRAY_TOOLTIP, window_title


class BrandingTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(APP_NAME, "TaskLoot")
        self.assertEqual(APP_NAME_ZH, "任务奖励管理工具")
        self.assertEqual(TRAY_TOOLTIP, "TaskLoot - 任务奖励管理工具")

    def test_window_title(self):
        self.assertEqual(window_title(), "TaskLoot")
        self.assertEqual(window_title("任务管理"), "任务管理 - TaskLoot")


if __name__ == "__main__":
    unittest.main()
