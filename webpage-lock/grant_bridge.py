# -*- coding: utf-8 -*-
"""网页锁 · 本地桥接服务（独立运行入口）。

TaskLoot 主程序已内置同一桥接服务，正常使用 TaskLoot 时无需运行本脚本。
本文件保留给单独调试或其它自律脚本使用：
  python webpage-lock/grant_bridge.py
  python webpage-lock/grant_bridge.py --grant
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src import webpage_lock_bridge as bridge  # noqa: E402
from src.webpage_lock_bridge import (  # noqa: E402
    ALLOWED_ORIGINS,
    HOST,
    MAX_BODY_BYTES,
    MAX_GRANT,
    PORT,
    Handler,
    create_server,
    grant_swipe,
    main,
    poll_pending,
)

if __name__ == "__main__":
    raise SystemExit(main())
