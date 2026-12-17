"""兼容旧导入路径：src.webpage_lock_bridge -> src.web_lock.bridge"""
from __future__ import annotations

from .web_lock.bridge import *  # noqa: F401,F403
from .web_lock.bridge import (
    ALLOWED_ORIGINS,
    HOST,
    MAX_BODY_BYTES,
    MAX_GRANT,
    PORT,
    Handler,
    WebpageLockBridge,
    _BridgeHTTPServer,
    consume_one_pending,
    create_server,
    default_pending_path,
    grant_swipe,
    main,
    pending_path,
    peek_pending,
    poll_pending,
    register_change_callback,
    unregister_change_callback,
)

# 兼容旧代码/测试直接赋值 PENDING_FILE（bridge._sync_pending_file 会读取此值）
PENDING_FILE = None
