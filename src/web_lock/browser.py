"""兼容旧路径：网页自控浏览器实现见 src/ui/focus_browser.py"""
from __future__ import annotations

from ..ui.focus_browser import (  # noqa: F401
    FocusBrowserWindow,
    browser_available,
    webengine_available,
)

__all__ = ["FocusBrowserWindow", "browser_available", "webengine_available"]
