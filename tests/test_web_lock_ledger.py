"""网页自控：老虎机点数 = 可刷次数（每日清零）回归测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock


class LedgerDailyResetTests(unittest.TestCase):
    def setUp(self):
        from src.web_lock import ledger

        self.ledger = ledger
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._orig = ledger.PENDING_FILE
        ledger.PENDING_FILE = Path(self.tmp.name) / "pending.json"
        self.addCleanup(self._restore)

    def _restore(self):
        self.ledger.PENDING_FILE = self._orig

    def test_one_point_equals_one_swipe_until_zero(self):
        ledger = self.ledger
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
            self.assertEqual(ledger.grant(3), 3)
            r1 = ledger.consume_view("v1")
            self.assertTrue(r1["accepted"])
            self.assertEqual((r1["pending"], r1["used_today"]), (2, 1))
            self.assertFalse(ledger.snapshot()["locked"])

            r2 = ledger.consume_view("v2")
            self.assertTrue(r2["accepted"])
            self.assertEqual((r2["pending"], r2["used_today"]), (1, 2))

            r3 = ledger.consume_view("v3")
            self.assertTrue(r3["accepted"])
            self.assertEqual((r3["pending"], r3["used_today"]), (0, 3))

            r4 = ledger.consume_view("v4")
            self.assertFalse(r4["accepted"])
            self.assertEqual(r4["reason"], "no_credit")
            self.assertEqual((r4["pending"], r4["used_today"]), (0, 3))

            snap = ledger.snapshot()
            self.assertTrue(snap["locked"])
            self.assertEqual(snap["reason"], "no_credit")
            self.assertEqual(snap["pending"], 0)

    def test_no_credit_does_not_go_negative(self):
        ledger = self.ledger
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
            r = ledger.consume_view("x")
            self.assertFalse(r["accepted"])
            self.assertEqual(r["reason"], "no_credit")
            self.assertEqual(r["pending"], 0)
            self.assertEqual(ledger.peek(), 0)

    def test_daily_reset_clears_pending_and_used_today(self):
        ledger = self.ledger
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
            ledger.grant(5)
            self.assertTrue(ledger.consume_view("a")["accepted"])
            self.assertTrue(ledger.consume_view("b")["accepted"])
            self.assertEqual(ledger.snapshot()["pending"], 3)

        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-18"):
            snap = ledger.snapshot()
            self.assertEqual(snap["pending"], 0)
            self.assertEqual(snap["used_today"], 0)
            self.assertEqual(snap["day"], "2026-12-18")
            self.assertTrue(snap["locked"])
            self.assertEqual(snap["reason"], "no_credit")

            # 新的一天点数从 0 开始累计，旧额度作废
            self.assertEqual(ledger.grant(2), 2)
            nxt = ledger.consume_view("c")
            self.assertTrue(nxt["accepted"])
            self.assertEqual((nxt["pending"], nxt["used_today"]), (1, 1))

    def test_grant_after_midnight_starts_from_zero(self):
        ledger = self.ledger
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
            ledger.grant(10)
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-18"):
            self.assertEqual(ledger.grant(4), 4)

    def test_duplicate_view_id_is_idempotent(self):
        ledger = self.ledger
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
            ledger.grant(2)
            first = ledger.consume_view("same-view")
            self.assertTrue(first["accepted"])
            self.assertFalse(first["duplicate"])
            self.assertEqual((first["pending"], first["used_today"]), (1, 1))

            again = ledger.consume_view("same-view")
            self.assertTrue(again["accepted"])
            self.assertTrue(again["duplicate"])
            self.assertEqual((again["pending"], again["used_today"]), (1, 1))

    def test_legacy_pending_file_is_kept_for_today(self):
        ledger = self.ledger
        path = ledger.pending_path()
        path.write_text(json.dumps({"pending": 8}), encoding="utf-8")
        with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
            snap = ledger.snapshot()
            self.assertEqual((snap["pending"], snap["used_today"]), (8, 0))
            self.assertFalse(snap["locked"])
            self.assertEqual(ledger.grant(2), 10)
            self.assertEqual(ledger.peek(), 10)

    def test_removed_daily_limit_setting_is_dropped(self):
        from src.models import AppState

        state = AppState.from_dict(
            {"settings": {"web_lock_daily_limit": 2, "gold_chance": 0.35}}
        )
        self.assertNotIn("web_lock_daily_limit", state.settings)
        self.assertEqual(state.settings["gold_chance"], 0.35)


class BridgeDailyResetTests(unittest.TestCase):
    def setUp(self):
        from src import webpage_lock_bridge as bridge

        self.bridge = bridge
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._orig = bridge.PENDING_FILE
        bridge.PENDING_FILE = Path(self.tmp.name) / "pending.json"

    def tearDown(self):
        self.bridge.PENDING_FILE = self._orig

    def _request(self, port, path, method="GET", data=None, origin=None):
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            method=method,
        )
        if origin:
            req.add_header("Origin", origin)
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_state_and_consume_without_daily_cap(self):
        svc = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(svc.start())
        try:
            port = svc.bound_port
            with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
                self.bridge.grant_swipe(3)

                _, state = self._request(port, "/state")
                self.assertEqual(state["pending"], 3)
                self.assertEqual(state["used_today"], 0)
                self.assertNotIn("daily_limit", state)
                self.assertFalse(state["locked"])

                _, first = self._request(
                    port, "/consume", method="POST", data={"view_id": "v1"}
                )
                self.assertTrue(first["accepted"])
                self.assertEqual(first["remaining"], 2)
                self.assertEqual(first["used_today"], 1)

                _, second = self._request(
                    port, "/consume", method="POST", data={"view_id": "v2"}
                )
                self.assertTrue(second["accepted"])
                self.assertEqual(second["remaining"], 1)

                _, third = self._request(
                    port, "/consume", method="POST", data={"view_id": "v3"}
                )
                self.assertTrue(third["accepted"])
                self.assertEqual(third["remaining"], 0)

                _, fourth = self._request(
                    port, "/consume", method="POST", data={"view_id": "v4"}
                )
                self.assertFalse(fourth["accepted"])
                self.assertEqual(fourth["reason"], "no_credit")
                self.assertEqual(fourth["remaining"], 0)
                self.assertEqual(fourth["used_today"], 3)

                _, state = self._request(port, "/state")
                self.assertTrue(state["locked"])
                self.assertEqual(state["reason"], "no_credit")
                self.assertEqual(state["pending"], 0)

                # 老虎机发点后立即解锁
                self.bridge.grant_swipe(2)
                _, state = self._request(port, "/state")
                self.assertFalse(state["locked"])
                self.assertEqual(state["pending"], 2)
        finally:
            svc.stop()

    def test_duplicate_view_id_does_not_double_consume(self):
        svc = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(svc.start())
        try:
            port = svc.bound_port
            with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
                self.bridge.grant_swipe(2)
                _, a = self._request(
                    port, "/consume", method="POST", data={"view_id": "dup"}
                )
                _, b = self._request(
                    port, "/consume", method="POST", data={"view_id": "dup"}
                )
                self.assertTrue(a["accepted"])
                self.assertTrue(b["accepted"])
                self.assertTrue(b["duplicate"])
                self.assertEqual(b["remaining"], 1)
                self.assertEqual(b["used_today"], 1)
        finally:
            svc.stop()

    def test_daily_rollover_zeros_credits_on_bridge(self):
        svc = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(svc.start())
        try:
            port = svc.bound_port
            with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
                self.bridge.grant_swipe(2)
                _, s1 = self._request(port, "/state")
                self.assertEqual(s1["pending"], 2)
                self.assertFalse(s1["locked"])

            with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-18"):
                _, s2 = self._request(port, "/state")
                self.assertEqual(s2["pending"], 0)
                self.assertEqual(s2["used_today"], 0)
                self.assertTrue(s2["locked"])
                self.assertEqual(s2["reason"], "no_credit")

                _, rejected = self._request(
                    port, "/consume", method="POST", data={"view_id": "next-day"}
                )
                self.assertFalse(rejected["accepted"])
                self.assertEqual(rejected["reason"], "no_credit")
        finally:
            svc.stop()

    def test_consume_origin_whitelist(self):
        import urllib.error

        svc = self.bridge.WebpageLockBridge(port=0)
        self.assertTrue(svc.start())
        try:
            port = svc.bound_port
            with mock.patch("src.web_lock.ledger.today_str", return_value="2026-12-17"):
                self.bridge.grant_swipe(2)
                try:
                    self._request(
                        port,
                        "/consume",
                        method="POST",
                        data={"view_id": "evil"},
                        origin="https://evil.example",
                    )
                    self.fail("非白名单 Origin 应被拒绝")
                except urllib.error.HTTPError as err:
                    self.assertEqual(err.code, 403)
                _, ok = self._request(
                    port,
                    "/consume",
                    method="POST",
                    data={"view_id": "dy"},
                    origin="https://www.douyin.com",
                )
                self.assertTrue(ok["accepted"])
                self.assertEqual(ok["remaining"], 1)
        finally:
            svc.stop()


if __name__ == "__main__":
    unittest.main()
