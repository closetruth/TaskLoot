"""网页自控额度账本（单一真相）。

存储沿用 webpage-lock 的 pending.json（兼容旧扩展/旧数据）：
    {"pending": N, "day": "YYYY-MM-DD", "used_today": U, "last_view_id": "..."}

- pending     当前可刷次数（老虎机点数发放；每点 = 1 次；跨天清零，当天不用作废）
- day/used_today  当天日期与已刷条数（仅用于展示，不设每日上限）
- last_view_id 最近一次成功扣次的滑动事件 id（网络重试幂等去重）

提供同进程原子额度操作；HTTP bridge 与内置浏览器都复用这里。
"""
from __future__ import annotations

import datetime
import json
import os
import threading
from pathlib import Path
from typing import Optional

# 测试可覆盖；默认存到 %APPDATA%\TaskLoot（其它平台 ~/.taskloot）。
PENDING_FILE: Optional[Path | str] = None
_LOCK = threading.Lock()


def today_str() -> str:
    """本地日期 YYYY-MM-DD（测试可 patch）。"""
    return datetime.date.today().isoformat()


def default_pending_path() -> Path:
    """待发放额度文件路径（与主存档数据目录同级）。"""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "TaskLoot" / "webpage_lock_pending.json"
    return Path.home() / ".taskloot" / "webpage_lock_pending.json"


def pending_path() -> Path:
    if PENDING_FILE is not None:
        return Path(PENDING_FILE)
    return default_pending_path()


def _read_state() -> dict:
    try:
        with open(pending_path(), encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        raw = {}
    try:
        pending = max(0, int(raw.get("pending", 0)))
    except Exception:
        pending = 0
    try:
        used = max(0, int(raw.get("used_today", 0)))
    except Exception:
        used = 0
    return {
        "pending": pending,
        "day": str(raw.get("day") or ""),
        "used_today": used,
        "last_view_id": str(raw.get("last_view_id") or ""),
    }


def _write_state(st: dict) -> None:
    path = pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = {
        "pending": int(st.get("pending", 0)),
        "day": str(st.get("day", "")),
        "used_today": int(st.get("used_today", 0)),
        "last_view_id": str(st.get("last_view_id", "")),
    }
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)


def _roll_day(st: dict) -> bool:
    """跨天处理：清零昨天剩余次数与今日已刷；旧文件无日期时补记今天。"""
    today = today_str()
    day = st.get("day") or ""
    if day == today:
        return False
    if not day:
        # 旧版 {"pending": N} 没有日期：视为今天已领取的额度，保留一次
        st["day"] = today
        return True
    st["day"] = today
    st["pending"] = 0
    st["used_today"] = 0
    st["last_view_id"] = ""
    return True


def peek() -> int:
    with _LOCK:
        st = _read_state()
        rolled = _roll_day(st)
        if rolled:
            _write_state(st)
        return st["pending"]


def grant(count: int = 1) -> int:
    """+count 次可刷次数（每点 = 1 次），返回余额；跨天后从 0 开始累计。"""
    try:
        n_add = int(count)
    except Exception:
        n_add = 1
    if n_add < 0:
        n_add = 0
    with _LOCK:
        st = _read_state()
        _roll_day(st)
        st["pending"] += n_add
        _write_state(st)
        return st["pending"]


def snapshot() -> dict:
    """查询当前状态；到点跨天时顺带清零并落盘。locked 仅由可刷次数是否为 0 决定。"""
    with _LOCK:
        st = _read_state()
        rolled = _roll_day(st)
        if rolled:
            _write_state(st)
        locked = st["pending"] <= 0
        return {
            "pending": st["pending"],
            "used_today": st["used_today"],
            "day": st["day"],
            "locked": locked,
            "reason": "no_credit" if locked else None,
        }


def consume_view(view_id: str = "") -> dict:
    """滑动一次：可刷次数 > 0 时原子扣 1 次并累计当天已刷条数。

    返回 {accepted, reason, pending, remaining, used_today, day, duplicate}。
    次数为 0 时拒绝且不扣；同一 view_id 重试只返回结果不重复扣。
    """
    vid = str(view_id or "")
    with _LOCK:
        st = _read_state()
        rolled = _roll_day(st)
        if vid and st["last_view_id"] == vid:
            return {
                "accepted": True,
                "reason": None,
                "pending": st["pending"],
                "remaining": st["pending"],
                "used_today": st["used_today"],
                "day": st["day"],
                "duplicate": True,
            }
        if st["pending"] > 0:
            st["pending"] -= 1
            st["used_today"] += 1
            st["last_view_id"] = vid
            _write_state(st)
            accepted = True
            reason = None
        else:
            if rolled:
                _write_state(st)
            accepted = False
            reason = "no_credit"
        return {
            "accepted": accepted,
            "reason": reason,
            "pending": st["pending"],
            "remaining": st["pending"],
            "used_today": st["used_today"],
            "day": st["day"],
            "duplicate": False,
        }


def consume_one() -> tuple[bool, int]:
    """兼容旧接口：扣 1 次，返回 (consumed, remaining)。"""
    result = consume_view("")
    return bool(result["accepted"]), int(result["pending"])


def drain() -> int:
    """取走并清零待发放额度，返回取走的数量（兼容旧扩展 /poll）。"""
    with _LOCK:
        st = _read_state()
        rolled = _roll_day(st)
        n = st["pending"]
        if n:
            st["pending"] = 0
            _write_state(st)
        elif rolled:
            _write_state(st)
    return n
