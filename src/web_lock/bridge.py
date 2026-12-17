"""可选 HTTP 兼容层（给旧网页锁扩展 / 内置浏览器子进程 / 外部脚本）。

端点：
  POST /grant    发放额度（拒绝带 Origin 的请求）
  GET  /poll     取走并清零（旧扩展领取）
  GET  /state    查询余额（内置浏览器轮询）
  POST /consume  扣 1 次（内置浏览器滑动；仅白名单 Origin / 无 Origin）
"""
from __future__ import annotations

import http.server
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from . import ledger

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
PORT = 8765
MAX_GRANT = 20
MAX_BODY_BYTES = 4096
ALLOWED_ORIGINS = {"https://www.douyin.com"}

# 兼容旧测试/旧代码：实际值由 shim(src.webpage_lock_bridge).PENDING_FILE 控制。
PENDING_FILE: Optional[Path | str] = None

_change_callbacks: list[Callable[[int], None]] = []
_callbacks_lock = threading.Lock()


def _sync_pending_file() -> None:
    # 兼容旧代码直接改 src.webpage_lock_bridge.PENDING_FILE 的用法
    try:
        import src.webpage_lock_bridge as shim

        ledger.PENDING_FILE = shim.PENDING_FILE
    except Exception:
        ledger.PENDING_FILE = PENDING_FILE


def default_pending_path() -> Path:
    """待发放额度文件路径（与主存档数据目录同级）。"""
    _sync_pending_file()
    return ledger.default_pending_path()


def pending_path() -> Path:
    _sync_pending_file()
    return ledger.pending_path()


def register_change_callback(cb: Callable[[int], None]) -> None:
    with _callbacks_lock:
        if cb not in _change_callbacks:
            _change_callbacks.append(cb)


def unregister_change_callback(cb: Callable[[int], None]) -> None:
    with _callbacks_lock:
        try:
            _change_callbacks.remove(cb)
        except ValueError:
            pass


def _notify_change(balance: int) -> None:
    with _callbacks_lock:
        callbacks = list(_change_callbacks)
    for cb in callbacks:
        try:
            cb(balance)
        except Exception:
            logger.warning("web_lock change callback failed", exc_info=True)


def grant_swipe(count: int = 1) -> int:
    """+count 次滑动额度，返回累计待发放数量。"""
    _sync_pending_file()
    n = ledger.grant(count)
    _notify_change(n)
    return n


def poll_pending() -> int:
    """取走并清零待发放额度，返回取走的数量。"""
    _sync_pending_file()
    n = ledger.drain()
    if n:
        _notify_change(0)
    return n


def peek_pending() -> int:
    _sync_pending_file()
    return ledger.peek()


def consume_one_pending() -> int:
    """扣 1 次额度（内置浏览器滑动），返回剩余。"""
    _sync_pending_file()
    ok, remaining = ledger.consume_one()
    if ok:
        _notify_change(remaining)
    return remaining


class Handler(http.server.BaseHTTPRequestHandler):
    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        _sync_pending_file()
        if self.path == "/poll":
            self._json({"pending": poll_pending()})
        elif self.path == "/state":
            self._json(ledger.snapshot())
        else:
            self._json({"error": "not found"}, 404)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except (TypeError, ValueError):
            raise ValueError("invalid content-length")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("invalid content-length")
        return self.rfile.read(length) if length else b""

    def _grant_count(self) -> int:
        raw = self._read_body()
        if not raw.strip():
            return 1
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid json")
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        count = payload.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int):
            raise ValueError("count must be an integer")
        if not 1 <= count <= MAX_GRANT:
            raise ValueError(f"count must be between 1 and {MAX_GRANT}")
        return count

    def _view_id(self) -> str:
        raw = self._read_body()
        if not raw.strip():
            return ""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid json")
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        view_id = payload.get("view_id", "")
        if not isinstance(view_id, str):
            raise ValueError("view_id must be a string")
        return view_id[:128]

    def do_POST(self) -> None:
        _sync_pending_file()
        if self.path == "/grant":
            # 浏览器里的任意网页都可能向 localhost 发 POST，拒绝带 Origin 的请求
            if self.headers.get("Origin"):
                self._json({"error": "forbidden"}, 403)
                return
            try:
                count = self._grant_count()
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            self._json({"ok": True, "granted": count, "pending": grant_swipe(count)})
        elif self.path == "/consume":
            # 只有抖音页面的滑动可以扣次：Origin 必须是白名单站点（本机脚本无 Origin 亦放行）
            origin = self.headers.get("Origin")
            if origin and origin not in ALLOWED_ORIGINS:
                self._json({"error": "forbidden"}, 403)
                return
            try:
                view_id = self._view_id()
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            result = ledger.consume_view(view_id)
            if result["accepted"] and not result.get("duplicate"):
                _notify_change(int(result["remaining"]))
            self._json({"ok": True, **result})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *args) -> None:
        pass  # 静默，避免刷屏


class _BridgeHTTPServer(http.server.ThreadingHTTPServer):
    # Windows 上 SO_REUSEADDR 允许重复绑定同一端口，会让“端口占用降级”失效。
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def create_server(host: str = HOST, port: int = PORT) -> _BridgeHTTPServer:
    _sync_pending_file()
    return _BridgeHTTPServer((host, port), Handler)


class WebpageLockBridge:
    """在后台线程运行网页锁桥接；端口被占用时优雅降级。"""

    def __init__(self, host: str = HOST, port: int = PORT) -> None:
        self.host = host
        self.port = port
        self._server: Optional[_BridgeHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def bound_port(self) -> Optional[int]:
        server = self._server
        if server is None:
            return None
        return int(server.server_address[1])

    def start(self) -> bool:
        if self._server is not None:
            return True
        try:
            server = create_server(self.host, self.port)
        except OSError as exc:
            logger.info(
                "网页锁桥接未启动（%s:%s 已被占用，可能已有桥接服务在运行）: %s",
                self.host,
                self.port,
                exc,
            )
            return False
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="webpage-lock-bridge",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "网页锁桥接已启动: http://%s:%s (poll=/poll, grant=/grant)",
            self.host,
            server.server_address[1],
        )
        return True

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is None:
            return
        try:
            server.shutdown()
        except Exception:
            logger.warning("关闭网页锁桥接失败", exc_info=True)
        finally:
            server.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)


def main(argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--grant" in args:
        n = grant_swipe()
        print(f"已 +1 次滑动，当前待发放 {n}")
        return 0
    server = create_server()
    print(f"桥接服务已启动：http://{HOST}:{PORT}  (poll=/poll, grant=/grant)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
