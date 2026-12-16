# -*- coding: utf-8 -*-
"""
网页锁 · 本地桥接服务

作用：让任意 Python 代码通过一次请求，给浏览器插件"网页锁" +1 次滑动额度。
浏览器插件会轮询 /poll 取走待发放的额度，因此本服务需要保持运行。

用法：
  1) 启动服务（保持运行）：
        python grant_bridge.py

  2) 在你的自律代码里，完成一个目标后调用其一：
        a) 命令行一次性加额度：
              python grant_bridge.py --grant
        b) 直接发 HTTP 请求：
              import urllib.request
              urllib.request.urlopen(urllib.request.Request(
                  "http://127.0.0.1:8765/grant", method="POST"))
        c) 导入函数调用：
              from grant_bridge import grant_swipe
              grant_swipe()   # +1 次滑动
"""
import http.server
import json
import os
import sys
import threading

HOST = "127.0.0.1"
PORT = 8765
HERE = os.path.dirname(os.path.abspath(__file__))
PENDING_FILE = os.path.join(HERE, "grant_pending.json")
# 只允许抖音页面读取 /poll；带 Origin 的 /grant 请求一律拒绝（防止网页偷偷给自己加额度）
ALLOWED_ORIGINS = {"https://www.douyin.com"}

_lock = threading.Lock()


def _read():
    try:
        with open(PENDING_FILE, encoding="utf-8") as f:
            return int(json.load(f).get("pending", 0))
    except Exception:
        return 0


def _write(n):
    tmp = PENDING_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pending": int(n)}, f)
    os.replace(tmp, PENDING_FILE)


def grant_swipe(count=1):
    """+count 次滑动额度（供你的自律代码 import 调用）"""
    with _lock:
        n = _read() + int(count)
        _write(n)
    return n


def poll_pending():
    """取走并清零待发放额度，返回取走的数量"""
    with _lock:
        n = _read()
        if n:
            _write(0)
    return n


class Handler(http.server.BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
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

    def do_GET(self):
        if self.path == "/poll":
            self._json({"pending": poll_pending()})
        elif self.path == "/state":
            self._json({"pending": _read()})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path == "/grant":
            # 浏览器里的任意网页都可能向 localhost 发 POST，拒绝带 Origin 的请求
            if self.headers.get("Origin"):
                self._json({"error": "forbidden"}, 403)
                return
            self._json({"ok": True, "pending": grant_swipe()})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *args):
        pass  # 静默，避免刷屏


def main():
    if "--grant" in sys.argv:
        n = grant_swipe()
        print(f"已 +1 次滑动，当前待发放 {n}")
        return
    srv = http.server.ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"桥接服务已启动：http://{HOST}:{PORT}  (poll=/poll, grant=/grant)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
