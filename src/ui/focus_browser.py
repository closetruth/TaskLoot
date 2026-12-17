"""通用网页自控浏览器入口（方案B：pywebview/WebView2 子进程）。

主进程 Qt 主线程不能被 pywebview 占用（pywebview 6 要求主线程且阻塞），
因此自控窗口以子进程运行：`python run.py --weblock douyin`。
额度经本地桥接（127.0.0.1:8765）读写同一账本文件，仍是单一真相。
"""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from typing import Optional

from ..paths import project_root
from ..web_lock.rules.base import SiteRule

logger = logging.getLogger(__name__)

_PYTHON = None  # 延迟取


def _python_exe() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        py = exe.with_name("python.exe")
        if py.exists():
            return str(py)
    return str(exe)


def browser_available() -> bool:
    """pywebview 可导入即认为可用（WebView2 运行时 Win10/11 自带）。"""
    try:
        import webview  # noqa: F401

        return True
    except Exception:
        return False


# 兼容旧调用名
webengine_available = browser_available


class FocusBrowserWindow:
    """管理网页自控子进程窗口（抖音规则）。重复打开时复用现有进程。"""

    def __init__(self, rule: SiteRule, parent: Optional[object] = None) -> None:
        self.rule = rule
        self._proc: Optional[subprocess.Popen] = None

    def show_and_focus(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            logger.info("网页自控窗口已在运行 (pid=%s)", proc.pid)
            return
        if getattr(sys, "frozen", False):
            cmd = [_python_exe(), "--weblock", self.rule.id]
        else:
            cmd = [_python_exe(), str(project_root() / "run.py"), "--weblock", self.rule.id]
        out = subprocess.DEVNULL
        log_fh = None
        try:
            from ..storage import get_data_dir

            log_path = get_data_dir() / "focus_browser.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = open(log_path, "ab")
            out = log_fh
        except Exception:
            log_fh = None
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(project_root()),
                stdout=out,
                stderr=out,
            )
            logger.info("网页自控窗口已启动 (%s, pid=%s)", self.rule.id, self._proc.pid)
        except OSError as exc:
            logger.error("启动网页自控窗口失败: %s", exc)
            raise
        finally:
            if log_fh is not None:
                try:
                    log_fh.close()
                except Exception:
                    pass

    def shutdown(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
