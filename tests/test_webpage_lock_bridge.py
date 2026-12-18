"""网页锁内置桥接服务回归测试。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock


class WebpageLockBridgeTests(unittest.TestCase):
    def setUp(self):
        from src import webpage_lock_bridge as bridge

        self.bridge = bridge
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._orig_pending = bridge.PENDING_FILE
        bridge.PENDING_FILE = Path(self.tmp.name) / "pending.json"

    def tearDown(self):
        self.bridge.PENDING_FILE = self._orig_pending

    def _request(self, port, path, method="GET", data=None):
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_start_grant_poll_and_stop(self):
        svc = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(svc.start())
        try:
            port = svc.bound_port
            code, body = self._request(port, "/grant", method="POST", data={"count": 5})
            self.assertEqual(code, 200)
            self.assertEqual(body["granted"], 5)
            self.assertEqual(body["pending"], 5)

            _, polled = self._request(port, "/poll")
            self.assertEqual(polled["pending"], 5)
            _, state = self._request(port, "/state")
            self.assertEqual(state["pending"], 0)
        finally:
            svc.stop()
        self.assertFalse(svc.running)

    def test_consume_endpoint_requires_douyin_origin(self):
        """内置浏览器扣次：无 Origin（本机脚本）放行，带非白名单 Origin 拒绝。"""
        svc = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(svc.start())
        try:
            port = svc.bound_port
            self.bridge.grant_swipe(2)

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/consume", method="POST", data=b""
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(body["remaining"], 1)

            bad = urllib.request.Request(
                f"http://127.0.0.1:{port}/consume", method="POST", data=b""
            )
            bad.add_header("Origin", "https://evil.example")
            try:
                urllib.request.urlopen(bad, timeout=3)
                self.fail("非白名单 Origin 应被拒绝")
            except urllib.error.HTTPError as err:
                self.assertEqual(err.code, 403)

            _, state = self._request(port, "/state")
            self.assertEqual(state["pending"], 1)
        finally:
            svc.stop()

    def test_port_conflict_degrades_without_error(self):
        first = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(first.start())
        self.addCleanup(first.stop)

        second = self.bridge.WebpageLockBridge(port=first.bound_port)
        self.assertFalse(second.start())
        self.assertFalse(second.running)

    def test_default_pending_path_uses_taskloot_appdata(self):
        with mock.patch.dict(
            os.environ, {"APPDATA": r"C:\Users\Test\AppData\Roaming"}
        ):
            path = self.bridge.default_pending_path()
        self.assertEqual(path.name, "webpage_lock_pending.json")
        self.assertEqual(path.parent.name, "TaskLoot")

    def test_application_quit_stops_embedded_bridge(self):
        from src.main import Application

        class _Inventory:
            gold = 0.0
            diamond = 0.0

        class _State:
            inventory = _Inventory()
            total_operations = 0
            tasks: list = []

        class _Stub:
            def __init__(self):
                self.state = _State()
                self.monitor = mock.Mock()
                self.sfx = mock.Mock()
                self.webpage_lock_bridge = mock.Mock()
                self.manager = mock.Mock()
                self.qt_app = mock.Mock()

            def _safe_save(self):
                pass

        stub = _Stub()
        Application.quit(stub)
        stub.webpage_lock_bridge.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
