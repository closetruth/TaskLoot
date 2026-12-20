"""老虎机弹窗离屏回归测试：三同大奖 / 两同微奖 / 点与试听券 / Esc 不丢奖。

历史 bug：Esc / 关闭窗口会绕过「收下」按钮，奖励 signal 未 emit 导致丢失。
机制：三同大奖、任意两同微奖（金 base×0.2 / 钻 base×0.05 / 点 1..10 幂律 / ♪ 1 张）；
三同点 = 5..20 幂律发放 count、三同♪ = 3 张试听券；前两轴同号仍演出近失悬念。
任何关闭路径都经 _finalize 恰好 emit 一次（可为空 SlotPrizes），重复收下不重复结算。
"""
from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.models import Reward
from src.ui.slot_machine import (
    SlotMachineDialog,
    SlotPrizes,
    _match_of,
    _PHYSICAL_STRIP,
    _PHYSICAL_LEN,
    _VIRTUAL_STRIPS,
    _VIRTUAL_LENS,
    _SYM_COIN,
    _SYM_DIAMOND,
    _SYM_POINT,
    _SYM_NOTE,
    _GRANT_COUNT_VALUES,
    _GRANT_COUNT_WEIGHTS,
    _TWO_PAIR_POINT_VALUES,
    _TWO_PAIR_POINT_WEIGHTS,
    compute_prizes,
    draw_grant_count,
    draw_pair_point_count,
    near_miss_symbol,
    spin_result,
    triple_probabilities,
    physical_strip_probabilities,
)

_app = QApplication.instance() or QApplication([])


class _StubRng:
    """uniform/randrange/choices 确定性返回，用于测试。"""

    def __init__(self, value: float = 1.0, song_index: int = 0, grant_count: int = 1) -> None:
        self.value = value
        self.song_index = song_index
        self.grant_count = grant_count

    def choice(self, seq):
        return seq[0]

    def uniform(self, lo: float, hi: float) -> float:
        return hi if self.value >= 1.0 else lo

    def randrange(self, n: int) -> int:
        return self.song_index % n

    def choices(self, population, weights=None):
        # 发放 count 时返回指定范围内的确定值；其余场景退回 population 首元素。
        if self.grant_count in population:
            return [self.grant_count]
        return [population[0]]

    def random(self) -> float:
        return self.value


def _pump(ms: int) -> None:
    for _ in range(ms // 20):
        _app.processEvents()
        QTest.qWait(20)
    _app.processEvents()


class _RecordingSfx:
    """记录调用的假 SfxPlayer，用 app.sfx 注入。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def play_slot_spin(self, axis: int = 0) -> None:
        self.calls.append("spin")

    def stop_slot_spin(self, axis: int | None = None) -> None:
        self.calls.append("stop")

    def play_slot_reel_stop(self) -> None:
        self.calls.append("reel")

    def play_slot_reel_tick(self) -> None:
        self.calls.append("tick")

    def play_slot_win(self) -> None:
        self.calls.append("win")

    def play_slot_near_miss(self) -> None:
        self.calls.append("near")

    def play_slot_suspense(self) -> None:
        self.calls.append("suspense")


class _SfxInjection(unittest.TestCase):
    """基类：把 _RecordingSfx 挂到 app.sfx，测试结束还原。"""

    _sfx: _RecordingSfx

    def setUp(self) -> None:
        super().setUp()
        self._sfx = _RecordingSfx()
        had = hasattr(_app, "sfx")
        old = getattr(_app, "sfx", None)
        _app.sfx = self._sfx

        def _restore() -> None:
            if had:
                _app.sfx = old
            else:
                try:
                    del _app.sfx
                except AttributeError:
                    pass

        self.addCleanup(_restore)


def _make_dialog(base: Reward | None = None, result=None, rng=None) -> SlotMachineDialog:
    dlg = SlotMachineDialog(
        base or Reward(), task_title="测试任务", result=result, rng=rng
    )
    dlg.show()
    _app.processEvents()
    return dlg


def _wait_result(dlg: SlotMachineDialog, timeout_ms: int = 12000) -> None:
    waited = 0
    while not dlg._result_shown and waited < timeout_ms:
        _pump(100)
        waited += 100


def _fast_forward_spin(dlg: SlotMachineDialog) -> None:
    """跳过起步加速段：把三轴置为满速并解锁「停」（测试不必真等 4 秒）。"""
    from src.ui.slot_machine import _SPIN_ACCEL_MS

    for reel in dlg._reels:
        reel._spin_elapsed_ms = _SPIN_ACCEL_MS
        reel._speed_scale = 1.0
    dlg._on_spin_up()


def _stop_and_wait(dlg: SlotMachineDialog, timeout_ms: int = 12000) -> None:
    """按下停轴再等揭晓（默认不自动停，测试需要主动触发）。"""
    _fast_forward_spin(dlg)
    dlg._press_stop()
    _wait_result(dlg, timeout_ms)


class PureFunctionTests(unittest.TestCase):
    """纯函数：三同判定 / 奖励计算 / 取样。"""

    def test_match_only_triple(self):
        self.assertEqual(_match_of(0, 0, 0), _SYM_COIN)
        self.assertEqual(_match_of(1, 1, 1), _SYM_DIAMOND)
        self.assertEqual(_match_of(2, 2, 2), _SYM_POINT)
        self.assertEqual(_match_of(3, 3, 3), _SYM_NOTE)
        self.assertIsNone(_match_of(0, 0, 2), "两同非三同（_match_of 只认三同）")
        self.assertIsNone(_match_of(0, 1, 2))
        self.assertIsNone(_match_of(2, 0, 2))

    def test_near_miss_detection(self):
        """只认前两轴同号：第三轴减速慢停才有"差一点"的悬念过程。"""
        self.assertEqual(near_miss_symbol((0, 0, 1)), _SYM_COIN, "金金钻 差一格")
        self.assertEqual(near_miss_symbol((3, 3, 2)), _SYM_NOTE, "♪♪点 差一格")
        self.assertEqual(near_miss_symbol((1, 1, 0)), _SYM_DIAMOND, "钻钻金 差一格")
        self.assertIsNone(near_miss_symbol((0, 0, 0)), "三同不是近失")
        self.assertIsNone(near_miss_symbol((0, 1, 2)), "全不同不是近失")
        self.assertIsNone(near_miss_symbol((0, 1, 1)), "后两轴同号无悬念过程，不算")
        self.assertIsNone(near_miss_symbol((0, 1, 0)), "首尾同号无悬念过程，不算")

    def test_triple_coin_scaling_and_fallback(self):
        hi = _StubRng(1.0)
        lo = _StubRng(0.0)
        self.assertAlmostEqual(
            compute_prizes(0, 0, 0, Reward(gold=2.0), hi).reward.gold, 8.0
        )
        self.assertAlmostEqual(compute_prizes(0, 0, 0, Reward(), hi).reward.gold, 4.0)
        self.assertAlmostEqual(
            compute_prizes(0, 0, 0, Reward(gold=2.0), lo).reward.gold, 3.0
        )

    def test_triple_diamond_scaling(self):
        hi = _StubRng(1.0)
        prizes = compute_prizes(1, 1, 1, Reward(diamond=5.0), hi)
        self.assertAlmostEqual(prizes.reward.diamond, 5.0)
        self.assertEqual(prizes.reward.gold, 0.0)
        self.assertAlmostEqual(compute_prizes(1, 1, 1, Reward(), hi).reward.diamond, 1.0)

    def test_triple_point_grants_power_law_count(self):
        prizes = compute_prizes(2, 2, 2, Reward(gold=2.0), _StubRng(grant_count=1))
        self.assertIn(prizes.grant_count, range(5, 21))
        self.assertTrue(prizes.reward.is_empty())
        self.assertEqual(prizes.song_tokens, {})

    def test_triple_point_upper_bound(self):
        prizes = compute_prizes(2, 2, 2, Reward(gold=2.0), _StubRng(grant_count=20))
        self.assertEqual(prizes.grant_count, 20)

    def test_grant_count_power_law_domain(self):
        """三同点 count 限定在 5..20，且权重单调递减（幂律）。"""
        self.assertEqual(_GRANT_COUNT_VALUES, list(range(5, 21)))
        self.assertEqual(
            list(_GRANT_COUNT_WEIGHTS),
            sorted(_GRANT_COUNT_WEIGHTS, reverse=True),
        )
        for _ in range(200):
            count = draw_grant_count()
            self.assertIn(count, range(5, 21))

    def test_pair_point_power_law_domain(self):
        """两同点 count 限定在 1..10，且权重单调递减（幂律）。"""
        self.assertEqual(_TWO_PAIR_POINT_VALUES, list(range(1, 11)))
        self.assertEqual(
            list(_TWO_PAIR_POINT_WEIGHTS),
            sorted(_TWO_PAIR_POINT_WEIGHTS, reverse=True),
        )
        for _ in range(200):
            count = draw_pair_point_count()
            self.assertIn(count, range(1, 11))

    def test_triple_note_gives_three_tokens(self):
        prizes = compute_prizes(3, 3, 3, Reward(gold=2.0), _StubRng())
        self.assertEqual(sum(prizes.song_tokens.values()), 3)
        self.assertTrue(prizes.reward.is_empty())

    def test_pair_coin_mini_reward(self):
        """两金（任意位置）→ 金币 base×0.2 微奖。"""
        prizes = compute_prizes(0, 0, 1, Reward(gold=2.0), _StubRng())
        self.assertAlmostEqual(prizes.reward.gold, 0.4)
        self.assertEqual(prizes.reward.diamond, 0.0)
        self.assertEqual(prizes.grant_count, 0)

    def test_pair_diamond_mini_reward(self):
        """两钻 → 钻石 base×0.05 微奖。"""
        prizes = compute_prizes(1, 1, 0, Reward(diamond=5.0), _StubRng())
        self.assertAlmostEqual(prizes.reward.diamond, 0.25)
        self.assertEqual(prizes.reward.gold, 0.0)

    def test_pair_point_grants_power_law_count(self):
        """两点（任意位置）→ 1..10 幂律 count。"""
        prizes = compute_prizes(1, 2, 2, Reward(), _StubRng(grant_count=7))
        self.assertEqual(prizes.grant_count, 7)
        self.assertTrue(prizes.reward.is_empty())
        self.assertIn(
            compute_prizes(1, 2, 2, Reward(), _StubRng(grant_count=10)).grant_count,
            range(1, 11),
        )
        self.assertIn(
            compute_prizes(1, 2, 2, Reward(), _StubRng(grant_count=1)).grant_count,
            range(1, 11),
        )

    def test_pair_note_gives_one_token(self):
        """两♪ → 1 张试听券。"""
        prizes = compute_prizes(3, 1, 3, Reward(), _StubRng())
        self.assertEqual(sum(prizes.song_tokens.values()), 1)
        self.assertTrue(prizes.reward.is_empty())

    def test_no_pair_no_prize(self):
        """全不同且无三同 → 空。"""
        prizes = compute_prizes(0, 2, 1, Reward(gold=5.0), _StubRng())
        self.assertTrue(prizes.is_empty())
        self.assertEqual(prizes.grant_count, 0)
        self.assertEqual(prizes.song_tokens, {})

    def test_prizes_apply_to_inventory(self):
        from src.models import Inventory

        inv = Inventory()
        prizes = SlotPrizes(reward=Reward(gold=2.5, diamond=0.5), grant_count=7)
        prizes.song_tokens = {"The Dawn": 2}
        prizes.apply(inv)
        self.assertAlmostEqual(inv.gold, 2.5)
        self.assertAlmostEqual(inv.diamond, 0.5)
        self.assertEqual(inv.song_token_count("The Dawn"), 2)

    def test_deliver_slot_prizes_posts_grant(self):
        """本地入账与外部发放分离：默认走同进程账本发放，且只发一次。"""
        from unittest import mock

        from src.models import Inventory
        from src.ui.slot_machine import deliver_slot_prizes

        inv = Inventory()
        prizes = SlotPrizes(reward=Reward(gold=1.0), grant_count=9)
        with (
            mock.patch("src.webpage_lock_bridge.grant_swipe", return_value=9) as grant,
            mock.patch("src.ui.slot_machine._post_grant") as post,
        ):
            deliver_slot_prizes(prizes, inv)
            grant.assert_called_once_with(9)
            post.assert_not_called()
        self.assertAlmostEqual(inv.gold, 1.0)

    def test_post_grant_targets_webpage_lock_bridge(self):
        """点数发放 POST 到 webpage-lock 桥接，并携带 count。"""
        import json
        from unittest import mock

        from src.ui.slot_machine import _post_grant

        class _Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch(
            "src.ui.slot_machine.urllib.request.urlopen", return_value=_Response()
        ) as urlopen:
            self.assertTrue(_post_grant(7))
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:8765/grant")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data.decode("utf-8")), {"count": 7})
        self.assertEqual(req.get_header("Content-type"), "application/json")

    def test_spin_result_membership(self):
        all_syms = set(_PHYSICAL_STRIP)
        for _ in range(200):
            result = spin_result()
            self.assertEqual(len(result), 3)
            self.assertTrue(all(s in all_syms for s in result))


class ReelDirectionTests(unittest.TestCase):
    """转轮方向回归：向下滚（上格符号下一帧落到中心）。"""

    def test_symbol_flows_downward(self):
        from src.ui.slot_machine import _ReelWidget

        reel = _ReelWidget()
        above = reel._symbol_at(-1)
        reel._offset += 1
        center_next = reel._symbol_at(0)
        self.assertEqual(above, center_next, "上格符号应落到中心（向下滚）")

    def test_stopping_at_symbol_lands_center(self):
        from src.ui.slot_machine import _ReelWidget

        reel = _ReelWidget()
        reel._offset = 0.0
        reel.start_spin()
        reel.stop_at(1)  # 钻
        for _ in range(2000):
            reel._on_tick()
            if reel.is_stopped():
                break
        self.assertTrue(reel.is_stopped())
        self.assertEqual(reel.center_symbol(), 1)


class SlowdownTests(unittest.TestCase):
    """减速停轴：所有轴都走阻尼减速，落定前明显变慢。"""

    def test_stop_reserves_braking_distance(self):
        """停点必须留出减速距离，否则来不及减速（观感仍是骤停）。"""
        from src.ui.slot_machine import _REEL_STOP_MS, _TICK_MS, _ReelWidget, _stop_min_dist

        for start in range(0, 22):
            for symbol in range(4):
                reel = _ReelWidget()
                reel._offset = float(start)
                reel.start_spin()
                reel.stop_at(symbol)
                # 距离按「按停那一帧的实际速度」反推，低速按停时同步缩短。
                need = _stop_min_dist(
                    _REEL_STOP_MS[0], reel._stop_v0 * (1000.0 / _TICK_MS)
                )
                self.assertGreaterEqual(
                    reel._target - reel._offset, need,
                    f"起点{start} 停{symbol}：距离不足减速所需",
                )

    def test_normal_stop_decelerates_before_halt(self):
        """普通停轴：末段步长显著小于匀速步长。"""
        from src.ui.slot_machine import _NORMAL_STEP, _ReelWidget

        reel = _ReelWidget()
        reel._offset = 0.0
        reel.start_spin()
        reel.stop_at(1)
        steps = []
        prev = reel._offset
        for _ in range(2000):
            reel._on_tick()
            steps.append(reel._offset - prev)
            prev = reel._offset
            if reel.is_stopped():
                break
        self.assertTrue(reel.is_stopped())
        self.assertEqual(reel.center_symbol(), 1)
        self.assertLess(min(steps[-6:]), _NORMAL_STEP * 0.5, "临近停点应显著减速")
        self.assertLess(min(steps[-6:]), max(steps[:6]))

    def test_suspense_stop_crawls_slower_than_normal(self):
        """悬念轴（前两轴同号）比普通轴更拖。"""
        from src.ui.slot_machine import _ReelWidget

        def frames(suspense_sym):
            from src.ui.slot_machine import _SPIN_ACCEL_MS

            reel = _ReelWidget()
            reel._offset = 0.0
            reel.start_spin()
            # 实际玩法在满速后才能按停：低速时刹车距离不足会触发时长下限。
            reel._spin_elapsed_ms = _SPIN_ACCEL_MS
            reel._speed_scale = 1.0
            reel.stop_at(1, suspense_sym=suspense_sym)
            count = 0
            for _ in range(4000):
                reel._on_tick()
                count += 1
                if reel.is_stopped():
                    break
            self.assertEqual(reel.center_symbol(), 1)
            return count

        self.assertGreater(frames(1), frames(None), "悬念停轴应更慢")

    def test_third_suspense_detection(self):
        from src.ui.slot_machine import third_has_suspense

        self.assertEqual(third_has_suspense((0, 0, 9)), 0, "金金 冲三同")
        self.assertEqual(third_has_suspense((2, 2, 9)), 2, "字字 冲三同")
        self.assertEqual(third_has_suspense((3, 3, 9)), 3, "♪♪ 冲三同")
        self.assertIsNone(third_has_suspense((0, 2, 9)), "金字 必然无三同，无悬念")
        self.assertIsNone(third_has_suspense((0, 1, 9)), "金钻混排无悬念")

    def test_point_and_note_weights_swapped(self):
        """点数与♪的虚拟带权重互换：点成高频，♪成稀有。"""
        probs = triple_probabilities()
        self.assertAlmostEqual(probs[_SYM_NOTE], 0.02511, places=4)
        self.assertAlmostEqual(probs[_SYM_POINT], 0.07452, places=4)
        from collections import Counter

        pairs: Counter[int] = Counter()
        total = len(_VIRTUAL_STRIPS[0]) * len(_VIRTUAL_STRIPS[1]) * len(_VIRTUAL_STRIPS[2])
        for s0 in _VIRTUAL_STRIPS[0]:
            for s1 in _VIRTUAL_STRIPS[1]:
                for s2 in _VIRTUAL_STRIPS[2]:
                    if s0 == s1 == s2:
                        continue
                    if s0 == s1 or s0 == s2:
                        pairs[s0] += 1
                    elif s1 == s2:
                        pairs[s1] += 1
        self.assertAlmostEqual(pairs[_SYM_POINT] / total, 0.3393, places=3)
        self.assertAlmostEqual(pairs[_SYM_NOTE] / total, 0.1840, places=3)

    def test_physical_strip_layout(self):
        """物理带22格，近失邻接：金/♪两侧必须是钻或点。"""
        self.assertEqual(_PHYSICAL_LEN, 22)
        from collections import Counter
        counts = Counter(_PHYSICAL_STRIP)
        self.assertEqual(counts[_SYM_COIN], 5)
        self.assertEqual(counts[_SYM_DIAMOND], 7)
        self.assertEqual(counts[_SYM_POINT], 7)
        self.assertEqual(counts[_SYM_NOTE], 3)
        high_freq = {_SYM_DIAMOND, _SYM_POINT}
        for i, sym in enumerate(_PHYSICAL_STRIP):
            if sym in (_SYM_COIN, _SYM_NOTE):
                above = _PHYSICAL_STRIP[(i - 1) % _PHYSICAL_LEN]
                below = _PHYSICAL_STRIP[(i + 1) % _PHYSICAL_LEN]
                self.assertIn(above, high_freq,
                              f"位置{i}的{sym}上方应为高频符号，实际{above}")
                self.assertIn(below, high_freq,
                              f"位置{i}的{sym}下方应为高频符号，实际{below}")

    def test_near_miss_and_suspense_follow_high_frequency_symbol(self):
        """高频符号（点）承担强悬念和重近失反馈，稀有♪轻处理。"""
        from src.ui.slot_machine import (
            _NEAR_MISS_BLINKS,
            _NEAR_MISS_TEXTS,
            _NEAR_MISS_WEIGHTS,
            _SUSPENSE_HEARTBEAT,
            _SUSPENSE_STOP_SCALE,
        )

        self.assertGreater(
            _SUSPENSE_STOP_SCALE[_SYM_POINT], _SUSPENSE_STOP_SCALE[_SYM_NOTE]
        )
        self.assertGreater(
            _NEAR_MISS_WEIGHTS[_SYM_POINT], _NEAR_MISS_WEIGHTS[_SYM_NOTE]
        )
        self.assertGreater(
            _NEAR_MISS_BLINKS[_SYM_POINT], _NEAR_MISS_BLINKS[_SYM_NOTE]
        )
        self.assertTrue(_SUSPENSE_HEARTBEAT[_SYM_POINT])
        self.assertFalse(_SUSPENSE_HEARTBEAT[_SYM_NOTE])
        self.assertNotEqual(
            _NEAR_MISS_TEXTS[_SYM_POINT], _NEAR_MISS_TEXTS[_SYM_NOTE]
        )

    def test_virtual_strip_symbol_consistency(self):
        """虚拟带中的符号必须是物理带中存在的符号。"""
        physical_syms = set(_PHYSICAL_STRIP)
        for reel_idx, vstrip in enumerate(_VIRTUAL_STRIPS):
            for sym in vstrip:
                self.assertIn(sym, physical_syms)

    def test_triple_probabilities_sum(self):
        """三同概率合计约10.5%。"""
        probs = triple_probabilities()
        total = sum(probs.values())
        self.assertAlmostEqual(total, 0.1052, places=2)

    def test_physical_vs_virtual_deception(self):
        """虚拟带第三轴金概率远低于物理带显示概率（欺骗性）。"""
        phys = physical_strip_probabilities()
        self.assertAlmostEqual(phys[_SYM_COIN], 5 / 22, places=2)
        v3_coin = sum(1 for s in _VIRTUAL_STRIPS[2] if s == _SYM_COIN) / len(_VIRTUAL_STRIPS[2])
        self.assertAlmostEqual(v3_coin, 6 / 72, places=2)
        self.assertLess(v3_coin, phys[_SYM_COIN],
                        "第三轴金概率应低于物理带显示概率")


class SlotMachineDialogTests(_SfxInjection):
    def test_manual_stop_stops_all_reels_and_keeps_result(self):
        """按一次「停」：三轴同时起刹、阻力递增，中心符号仍是预设结果。"""
        dlg = _make_dialog(Reward(), result=(1, 3, 1))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _fast_forward_spin(dlg)
        _pump(100)
        self.assertFalse(dlg._reels[0].is_stopped(), "测试前提：尚在转动")
        dlg._stop_btn.click()
        _app.processEvents()
        self.assertTrue(
            dlg._reels[0].is_stopping(), "第一轴应立即开始停",
        )
        self.assertTrue(
            dlg._reels[2].is_stopping(), "第三轴也应同帧起刹（不再延迟）",
        )
        self.assertGreater(
            dlg._reels[2]._stop_ms, dlg._reels[0]._stop_ms,
            "第三轴时长更长 → 落定更晚",
        )
        _wait_result(dlg)
        self.assertEqual(
            [r.center_symbol() for r in dlg._reels], [1, 3, 1],
            "手动停轴不得改变结果",
        )
        dlg._close_btn.click()
        _app.processEvents()
        self.assertEqual(len(got), 1)
        dlg.close()

    def test_manual_stop_via_space_key(self):
        dlg = _make_dialog(Reward(), result=(0, 0, 0))
        _fast_forward_spin(dlg)
        _pump(100)
        QTest.keyClick(dlg, Qt.Key_Space)
        _app.processEvents()
        self.assertTrue(dlg._reels[0].is_stopping())
        _wait_result(dlg)
        self.assertEqual([r.center_symbol() for r in dlg._reels], [0, 0, 0])
        dlg.close()

    def test_manual_stop_disabled_after_reveal(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 0))
        _stop_and_wait(dlg)
        self.assertFalse(dlg._stop_btn.isEnabled(), "揭晓后停轴按钮应禁用")
        dlg._press_stop()  # 直接调用也不应改变任何状态
        self.assertTrue(dlg._result_shown)
        dlg.close()

    def test_manual_stop_twice_is_safe(self):
        """连按两次不应报错或改变结果。"""
        dlg = _make_dialog(Reward(), result=(1, 1, 0))
        _fast_forward_spin(dlg)
        _pump(100)
        dlg._press_stop()
        dlg._press_stop()
        _app.processEvents()
        _stop_and_wait(dlg)
        self.assertEqual([r.center_symbol() for r in dlg._reels], [1, 1, 0])
        dlg.close()

    def test_no_auto_stop_without_press(self):
        """不按「停」就不揭晓（兜底 10 秒，测试只等 2.5 秒）。"""
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 0))
        _pump(2500)
        self.assertFalse(dlg._result_shown, "未按停时不应自动揭晓")
        self.assertFalse(dlg._close_btn.isEnabled())
        for reel in dlg._reels:
            self.assertFalse(reel.is_stopped(), "三轴应持续转动")
        _stop_and_wait(dlg)
        self.assertTrue(dlg._result_shown, "按下停轴后应揭晓")
        dlg.close()

    def test_fallback_timer_is_armed(self):
        """兜底 10 秒计时器已挂上，防止模态窗无限卡住。"""
        dlg = _make_dialog(Reward(), result=(0, 0, 0))
        self.assertTrue(dlg._stop_timers, "应有兜底计时器")
        self.assertTrue(any(t.isActive() for t in dlg._stop_timers))
        dlg.close()

    def test_stop_locked_until_full_speed(self):
        """起步加速段未走完不能按停：按钮禁用、按停/空格均无效。"""
        from src.ui.slot_machine import _SPIN_ACCEL_MS

        dlg = _make_dialog(Reward(), result=(0, 0, 0))
        self.assertFalse(dlg._stop_ready, "刚开转时应处于加速段")
        self.assertFalse(dlg._stop_btn.isEnabled(), "加速段「停」按钮应禁用")
        for reel in dlg._reels:
            self.assertFalse(reel.is_at_full_speed(), "刚开转时尚未到满速")
        dlg._press_stop()
        QTest.keyClick(dlg, Qt.Key_Space)
        _app.processEvents()
        for reel in dlg._reels:
            self.assertFalse(reel.is_stopping(), "加速段按停应无效")
        # 真等加速段结束，确认解锁
        waited = 0
        while not dlg._stop_ready and waited < _SPIN_ACCEL_MS + 1000:
            _pump(100)
            waited += 100
        self.assertTrue(dlg._stop_ready, "加速结束后应解锁")
        self.assertTrue(dlg._stop_btn.isEnabled(), "加速结束后「停」按钮应可用")
        dlg._press_stop()
        self.assertTrue(dlg._reels[0].is_stopping(), "满速后按停应立即起刹")
        _wait_result(dlg)
        self.assertEqual([r.center_symbol() for r in dlg._reels], [0, 0, 0])
        dlg.close()

    def test_near_miss_grazes_payline(self):
        """真机式近失：第三轴停稳时热符号挂在赔付线正上方（擦线而过）。"""
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 1))  # 金金钻
        _stop_and_wait(dlg)
        reel = dlg._reels[2]
        idx = int(reel._offset) % _PHYSICAL_LEN
        center = _PHYSICAL_STRIP[idx]
        above = _PHYSICAL_STRIP[(idx + 1) % _PHYSICAL_LEN]
        self.assertEqual(center, _SYM_DIAMOND, "第三轴停在预设结果")
        self.assertEqual(above, _SYM_COIN, "热符号（金）应挂在赔付线上方")
        dlg.close()

    def test_physical_strip_covers_most_graze_combos(self):
        """物理带排列应覆盖绝大多数"某符号上方是热符号"的近失画面。"""
        n = _PHYSICAL_LEN
        avail = {
            (sym, graze): any(
                _PHYSICAL_STRIP[i] == sym and _PHYSICAL_STRIP[(i + 1) % n] == graze
                for i in range(n)
            )
            for sym in (0, 1, 2, 3)
            for graze in (0, 1, 2, 3)
            if sym != graze
        }
        covered = sum(1 for v in avail.values() if v)
        self.assertGreaterEqual(
            covered, 10, f"擦线组合覆盖不足：{covered}/12"
        )

    def test_triple_coin_awards_once(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 0))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        self.assertTrue(dlg._result_shown)
        self.assertTrue(dlg._close_btn.isEnabled())
        dlg._close_btn.click()
        _app.processEvents()
        self.assertEqual(len(got), 1)
        self.assertTrue(1.5 <= got[0].reward.gold <= 4.0)
        self.assertTrue(dlg._finalized)
        dlg._close_btn.click()
        self.assertEqual(len(got), 1, "重复收下不得重复结算")
        dlg.close()

    def test_point_triple_shows_and_awards(self):
        dlg = _make_dialog(Reward(), result=(2, 2, 2), rng=_StubRng(grant_count=5))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        self.assertIn("三同点", dlg._result_label.text())
        dlg._close_btn.click()
        _app.processEvents()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].grant_count, 5)
        self.assertIn("win", self._sfx.calls)
        dlg.close()

    def test_note_triple_shows_and_awards(self):
        dlg = _make_dialog(Reward(), result=(3, 3, 3), rng=_StubRng())
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        self.assertIn("三同♪", dlg._result_label.text())
        dlg._close_btn.click()
        _app.processEvents()
        self.assertEqual(sum(got[0].song_tokens.values()), 3)
        dlg.close()

    def test_pair_point_prize_shown(self):
        """点点金：两同点发 1..10 点。"""
        dlg = _make_dialog(Reward(), result=(2, 2, 0), rng=_StubRng(grant_count=7))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        self.assertIn("两同点", dlg._result_label.text())
        self.assertIn("+7", dlg._result_label.text())
        dlg._close_btn.click()
        _app.processEvents()
        self.assertEqual(got[0].grant_count, 7)
        dlg.close()

    def test_pair_reward_keeps_near_miss_reveal(self):
        """两同金发微奖，但仍保留「差一点」近失演出。"""
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 1))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        self.assertIn("两同金", dlg._result_label.text())
        self.assertNotIn("near", self._sfx.calls, "揭晓前不应立刻播近失音")
        self.assertFalse(dlg._near_miss_label.isVisible())
        _pump(500)
        self.assertIn("near", self._sfx.calls)
        self.assertTrue(dlg._near_miss_label.isVisible())
        dlg._close_btn.click()
        _app.processEvents()
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0].reward.gold, 0.2)
        dlg.close()

    def test_escape_during_spin_still_awards(self):
        """转动中 Esc：跳过后仍必须结算一次（历史 bug：奖励丢失）。"""
        dlg = _make_dialog(Reward(), result=(1, 1, 1))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _pump(300)
        self.assertFalse(dlg._reels[0].is_stopped(), "测试前提：第一轴应仍在转")
        QTest.keyClick(dlg, Qt.Key_Escape)
        _app.processEvents()
        self.assertEqual(len(got), 1, "转动中 Esc 必须结算一次奖励")
        self.assertTrue(0.3 <= got[0].reward.diamond <= 1.0)
        self.assertFalse(dlg.isVisible())
        self.assertIn("stop", self._sfx.calls)
        dlg.close()

    def test_escape_immediately_awards(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 0))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        QTest.keyClick(dlg, Qt.Key_Escape)
        _app.processEvents()
        self.assertEqual(len(got), 1)
        self.assertFalse(dlg.isVisible())
        self.assertIn("stop", self._sfx.calls)
        dlg.close()

    def test_reject_after_reveal_awards_once(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 1))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        dlg.reject()
        self.assertEqual(len(got), 1, "揭晓后 Esc 必须结算奖励")
        self.assertAlmostEqual(got[0].reward.gold, dlg.prizes().reward.gold)
        dlg.close()

    def test_close_stops_timers(self):
        dlg = _make_dialog(Reward(), result=(0, 1, 0))
        got: list[SlotPrizes] = []
        dlg.prize_decided.connect(got.append)
        _stop_and_wait(dlg)
        dlg.close()
        _app.processEvents()
        self.assertTrue(dlg._finalized)
        self.assertEqual(len(got), 1)
        for reel in dlg._reels:
            self.assertFalse(reel._timer.isActive(), "轴计时器必须停")
        for timer in dlg._stop_timers:
            self.assertFalse(timer.isActive(), "停轴计时器必须停")
        self.assertIn("stop", self._sfx.calls)

    def test_spin_sfx_plays_reel_ticks_and_win(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 0))
        _stop_and_wait(dlg)
        self.assertEqual(self._sfx.calls[0], "spin")
        self.assertEqual(self._sfx.calls.count("reel"), 3)
        self.assertIn("win", self._sfx.calls)
        self.assertIn("stop", self._sfx.calls)
        dlg.close()

    def test_chest_claim_opens_slot_and_prizes_land(self):
        """集成回归：领宝箱弹老虎机，产出入账。"""
        import tempfile
        from pathlib import Path
        from unittest import mock

        from src.models import AppState
        from src.power_monitor import PowerMonitor
        from src.task_manager import TaskManager
        from src.widget import FloatingWidget

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = AppState()
        manager = TaskManager(state, PowerMonitor())
        manager._intervals_path = Path(tmp.name) / "runtime_intervals.json"
        widget = FloatingWidget(state, manager)
        widget.show()
        _app.processEvents()

        captured: list[SlotMachineDialog] = []

        def _fake_exec(self: SlotMachineDialog) -> None:
            captured.append(self)

        with mock.patch.object(SlotMachineDialog, "exec", new=_fake_exec):
            widget.roll_progress_bar.chest_claimed.emit(0, 4)
        self.assertEqual(len(captured), 1, "领宝箱应弹一次老虎机")
        self.assertEqual(state.inventory.chest_counts_by_rarity()[4], 1)
        self.assertEqual(captured[0]._task_title, "传奇宝箱")
        self.assertTrue(captured[0]._base.is_empty())
        before_gold = state.inventory.gold
        captured[0].prize_decided.emit(SlotPrizes(reward=Reward(gold=2.5)))
        self.assertAlmostEqual(state.inventory.gold, before_gold + 2.5)
        widget.close()
        widget.deleteLater()
        _app.processEvents()

    def test_subtask_claim_opens_slot_and_prizes_land(self):
        """集成回归：子任务「完成并领取」也弹老虎机，产出入账。"""
        import tempfile
        from pathlib import Path
        from unittest import mock

        from src.main import Application
        from src.models import AppState
        from src.power_monitor import PowerMonitor
        from src.task_manager import TaskManager
        from src.widget import FloatingWidget

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = AppState()
        manager = TaskManager(state, PowerMonitor())
        manager._intervals_path = Path(tmp.name) / "runtime_intervals.json"
        widget = FloatingWidget(state, manager)
        widget.show()
        _app.processEvents()

        class _Stub:
            def __init__(self) -> None:
                self.state = state
                self.widget = widget
                self.saved = 0
                self.notified: list[str] = []

            def _notify_subtask_claim(self, reward, *, title: str = "") -> None:
                self.notified.append(title)

            def _safe_save(self) -> None:
                self.saved += 1

        stub = _Stub()
        captured: list[SlotMachineDialog] = []

        def _fake_exec(self: SlotMachineDialog) -> None:
            captured.append(self)

        with mock.patch.object(SlotMachineDialog, "exec", new=_fake_exec):
            Application._on_subtask_claimed(
                stub, "阅读文档", Reward(gold=2.0, diamond=0.5)
            )
        self.assertEqual(len(captured), 1)
        self.assertIn("子任务完成", captured[0]._task_title)
        self.assertEqual(stub.notified, ["阅读文档"])
        before_gold = state.inventory.gold
        captured[0].prize_decided.emit(SlotPrizes(reward=Reward(gold=1.5)))
        self.assertAlmostEqual(state.inventory.gold, before_gold + 1.5)
        self.assertEqual(stub.saved, 1)
        widget.close()
        widget.deleteLater()
        _app.processEvents()


class HighlightTests(_SfxInjection):
    """中奖高亮：只亮中线格 + 渐亮强度动画 + 两同双格高亮。"""

    def test_flash_animates_strength(self):
        from src.ui.slot_machine import _SYM_COIN, _ReelWidget

        reel = _ReelWidget()
        reel.show()
        reel.set_flash(_SYM_COIN)
        self.assertIsNotNone(reel._flash_anim)
        _pump(300)
        self.assertGreater(reel._flash_strength, 0.9, "渐亮应在 150ms 内到 1.0")
        reel.set_flash(None)
        self.assertEqual(reel._flash_strength, 0.0)
        reel.close()

    def test_triple_highlights_all_three_reels(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 0, 0))
        _stop_and_wait(dlg)
        for reel in dlg._reels:
            self.assertIsNotNone(reel._flash, "三同格应设高亮色")
        dlg.close()

    def test_pair_highlights_matching_reels(self):
        """两同点：只有那对同号的两轴亮，另一轴不高亮。"""
        dlg = _make_dialog(Reward(), result=(2, 2, 0), rng=_StubRng())
        _stop_and_wait(dlg)
        self.assertIsNotNone(dlg._reels[0]._flash, "两同轴应亮")
        self.assertIsNotNone(dlg._reels[1]._flash, "两同轴应亮")
        self.assertIsNone(dlg._reels[2]._flash, "未同轴不应高亮")
        dlg.close()

    def test_no_prize_no_flash(self):
        dlg = _make_dialog(Reward(gold=1.0), result=(0, 1, 2))
        _stop_and_wait(dlg)
        for reel in dlg._reels:
            self.assertIsNone(reel._flash, "未中奖不应高亮")
        dlg.close()


class SongTokenTests(unittest.TestCase):
    """试听券：存取 / 耗券 / 持久化。"""

    def test_add_and_consume(self):
        from src.models import Inventory

        inv = Inventory()
        inv.add_song_token("The Dawn", 2)
        self.assertEqual(inv.song_token_count("The Dawn"), 2)
        self.assertTrue(inv.consume_song_token("The Dawn"))
        self.assertEqual(inv.song_token_count("The Dawn"), 1)
        self.assertTrue(inv.consume_song_token("The Dawn"))
        self.assertEqual(inv.song_token_count("The Dawn"), 0)
        self.assertFalse(inv.consume_song_token("The Dawn"), "没券时应返回 False")
        self.assertNotIn("The Dawn", inv.song_tokens, "零张应从字典移除")

    def test_roundtrip_serialization(self):
        from src.models import Inventory

        inv = Inventory()
        inv.add_song_token("Geordie", 3)
        data = inv.to_dict()
        self.assertEqual(data["song_tokens"], {"Geordie": 3})
        restored = Inventory.from_dict(data)
        self.assertEqual(restored.song_token_count("Geordie"), 3)

    def test_from_dict_ignores_bad_entries(self):
        from src.models import Inventory

        inv = Inventory.from_dict(
            {"song_tokens": {"Good": 2, "Zero": 0, "Bad": "x", "": 5}}
        )
        self.assertEqual(inv.song_token_count("Good"), 2)
        self.assertEqual(inv.song_token_count("Zero"), 0)
        self.assertEqual(inv.song_token_count("Bad"), 0)
        self.assertEqual(inv.song_tokens, {"Good": 2})


if __name__ == "__main__":
    unittest.main()
