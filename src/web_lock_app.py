"""网页锁 · 内置抖音窗口子进程（pywebview / WebView2 · Edge 内核）。

由主程序 spawn：`python run.py --weblock douyin`
- WebView2(Edge) 内核渲染，抖音环境检测按正常 Edge 放行
- 页面注入脚本通过 pywebview js_api（window.pywebview.api）读写额度：
    getState()      → 子进程代理 GET  http://127.0.0.1:8765/state
    consume(vid)    → 子进程代理 POST http://127.0.0.1:8765/consume
  这样不依赖页面跨域 fetch，也不受 localhost 私有网络策略影响；
  账本仍由主进程桥接单一持有。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import urllib.request
from pathlib import Path
from typing import Optional

from .web_lock.rules.douyin import DOUYIN_RULE

logger = logging.getLogger(__name__)

BRIDGE_BASE = "http://127.0.0.1:8765"
BRIDGE_TIMEOUT = 1.5

_RULES = {
    "douyin": {
        "id": DOUYIN_RULE.id,
        "title": "TaskLoot - 抖音网页版自控",
        "url": DOUYIN_RULE.home_url,
        "hosts": DOUYIN_RULE.allowed_hosts + ("douyin.com",),
        "inject": DOUYIN_RULE.inject_js,
    },
}


def storage_root(rule_id: str) -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        new_profile = Path(base) / "TaskLoot" / "webview2_profile" / rule_id
        old_profile = Path(base) / "AimLoot" / "webview2_profile" / rule_id
    else:
        new_profile = Path.home() / ".taskloot" / "webview2_profile" / rule_id
        old_profile = Path.home() / ".aimloot" / "webview2_profile" / rule_id
    # 保留旧版 WebView2 登录态；新目录没有 profile 时沿用旧 profile
    if not new_profile.exists() and old_profile.exists():
        return old_profile
    return new_profile


def inject_js(rule: dict) -> str:
    root = Path(__file__).resolve().parents[1]
    js_path = root / "assets" / "web_lock" / rule["inject"]
    try:
        return js_path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("读取注入脚本失败: %s", js_path)
        return ""


def _bridge_json(path: str, method: str = "GET", payload: Optional[dict] = None) -> dict:
    url = BRIDGE_BASE + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=BRIDGE_TIMEOUT) as resp:
        raw = resp.read().decode("utf-8")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("bridge returned non-object")
    return result


class FocusLockApi:
    """暴露给页面 JS 的额度接口（window.pywebview.api）。"""

    def getState(self) -> dict:
        return _bridge_json("/state")

    def consume(self, view_id: str = "") -> dict:
        result = _bridge_json(
            "/consume", "POST", {"view_id": str(view_id or "")}
        )
        logger.info(
            "web_lock consume accepted=%s reason=%s remaining=%s used_today=%s day=%s",
            result.get("accepted"),
            result.get("reason"),
            result.get("remaining"),
            result.get("used_today"),
            result.get("day"),
        )
        return result


def run(rule_key: str = "douyin") -> int:
    try:
        import webview
    except ImportError:
        print("未安装 pywebview：pip install pywebview", file=sys.stderr)
        return 1

    rule = _RULES.get(rule_key) or _RULES["douyin"]
    profile = storage_root(rule["id"])
    profile.mkdir(parents=True, exist_ok=True)
    js = inject_js(rule)

    window = webview.create_window(
        rule["title"],
        url=rule["url"],
        width=1180,
        height=780,
        min_size=(820, 560),
        text_select=True,
        js_api=FocusLockApi(),
    )

    def on_loaded() -> None:
        url = ""
        try:
            url = (window.get_current_url() or "").lower()
        except Exception:
            logger.warning("读取当前 URL 失败，回退到窗口 URL", exc_info=True)
        if not url:
            url = (
                getattr(window, "real_url", "")
                or getattr(window, "original_url", "")
                or ""
            ).lower()
        if not any(h in url for h in rule["hosts"]):
            # 只允许在目标站点内浏览，跳出即带回首页
            try:
                window.load_url(rule["url"])
            except Exception:
                logger.debug("回到首页失败", exc_info=True)
            return
        if js:
            try:
                window.evaluate_js(js)
                logger.info("web_lock 注入脚本完成: %s", url)
            except Exception:
                logger.warning("注入 web_lock 脚本失败", exc_info=True)

    window.events.loaded += on_loaded
    webview.start(storage_path=str(profile), private_mode=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = argv if argv is not None else sys.argv[1:]
    rule_key = args[0] if args else "douyin"
    return run(rule_key)


if __name__ == "__main__":
    raise SystemExit(main())
