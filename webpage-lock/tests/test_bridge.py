# -*- coding: utf-8 -*-
"""运行：python tests/test_bridge.py"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import grant_bridge  # noqa: E402


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = grant_bridge.bridge.PENDING_FILE
        grant_bridge.bridge.PENDING_FILE = os.path.join(self.tmp.name, "pending.json")
        self.srv = grant_bridge.create_server(port=0)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=2)
        grant_bridge.bridge.PENDING_FILE = self._orig
        self.tmp.cleanup()

    def _req(self, path, method="GET", headers=None, data=None):
        body = None
        if data is not None:
            body = data if isinstance(data, (bytes, bytearray)) else json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=body,
            method=method,
            headers=headers or {},
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.status, dict(r.headers), json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                return e.code, dict(e.headers), json.loads(e.read().decode("utf-8"))
            finally:
                e.close()

    def test_grant_poll_state_flow(self):
        code, _, body = self._req("/grant", method="POST")
        self.assertEqual(code, 200)
        self.assertEqual(body["granted"], 1)
        self.assertEqual(body["pending"], 1)

        code, _, body = self._req("/state")
        self.assertEqual(body["pending"], 1)

        code, _, body = self._req("/poll")
        self.assertEqual(code, 200)
        self.assertEqual(body["pending"], 1)

        code, _, body = self._req("/poll")
        self.assertEqual(body["pending"], 0)

    def test_grant_accepts_count_body(self):
        code, _, body = self._req("/grant", method="POST", data={"count": 7})
        self.assertEqual(code, 200)
        self.assertEqual(body["granted"], 7)
        self.assertEqual(body["pending"], 7)

        _, _, state = self._req("/state")
        self.assertEqual(state["pending"], 7)

        _, _, polled = self._req("/poll")
        self.assertEqual(polled["pending"], 7)

    def test_grant_rejects_invalid_count(self):
        for bad in (
            {"count": 0},
            {"count": -1},
            {"count": 21},
            {"count": "3"},
            {"count": True},
            {"count": 2.5},
            b"{not json",
        ):
            with self.subTest(bad=bad):
                code, _, body = self._req("/grant", method="POST", data=bad)
                self.assertEqual(code, 400)
                self.assertIn("error", body)
        _, _, state = self._req("/state")
        self.assertEqual(state["pending"], 0)

    def test_browser_origin_cannot_grant(self):
        code, _, body = self._req(
            "/grant", method="POST", headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(code, 403)
        _, _, state = self._req("/state")
        self.assertEqual(state["pending"], 0)

    def test_cors_only_for_douyin(self):
        _, headers, _ = self._req(
            "/poll", headers={"Origin": "https://www.douyin.com"}
        )
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "https://www.douyin.com")

        _, headers, _ = self._req("/poll", headers={"Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_grant_swipe_accumulates(self):
        self.assertEqual(grant_bridge.grant_swipe(), 1)
        self.assertEqual(grant_bridge.grant_swipe(3), 4)
        self.assertEqual(grant_bridge.poll_pending(), 4)
        self.assertEqual(grant_bridge.poll_pending(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
