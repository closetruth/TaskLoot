// TaskLoot web_lock inject for Douyin (WebView2 subprocess · pywebview js_api bridge)
// 参照 webpage-lock/content.js：
//   - 第一条视频作为基准不扣次，之后每次切换扣 1 次；
//   - 可刷次数来自老虎机点数（1 点 = 1 次，每天 00:00 清零，当天不用作废）；
//   - 次数归零 -> 纯黑全屏遮罩 + 隐藏视频 + 冻结播放 + 拦截滚动/翻页；
//   - 解锁后恢复锁屏前的播放与静音状态。
// 余额由主进程账本原子判定，页面通过 window.pywebview.api 调用：
//   api.getState() -> { pending, used_today, day, locked, reason }
//   api.consume(view_id) -> { accepted, reason, remaining, used_today, day, ... }
(function () {
  "use strict";
  if (window.__tasklootWebLockInjected) return;
  window.__tasklootWebLockInjected = true;

  const POLL_MS = 1000;
  const OVERLAY_ID = "dy-discipline-lock";
  const LOCK_CLASS = "dy-discipline-locked";
  const LOCK_STYLE_ID = "dy-discipline-lock-style";
  const BADGE_ID = "dy-discipline-badge";
  const SPEED_BTN_ID = "dy-discipline-speed";
  const SPEED_KEY = "taskloot_web_lock_speed";
  const SPEEDS = [1, 3, 4];
  // 需要拦截的滚动/翻页事件（wheel=鼠标滚轮，touchmove=触屏，keydown=键盘翻页）
  const blockedEvents = ["wheel", "touchmove", "keydown"];

  let overlay = null;
  let badge = null;
  let speedBtn = null;
  let speedRate = 1;
  let initialized = false;   // 是否已建立“首条基准”
  let lastElem = null;       // 当前槽位的 <video>
  let lastSrc = "";          // 当前视频源，用于同元素换源兜底判定
  let scrollTimer = null;
  let locked = false;
  const frozen = new Map();  // 锁死期间被暂停/静音的视频 -> { muted, wasPlaying }
  let mutationTimer = null;
  let lastScrollAt = 0;

  let bridge = null;
  let credits = 0;
  let usedToday = 0;
  let bridgeOffline = false;
  let stateKnown = false;
  let pendingConsume = false;
  let viewSeq = 0;
  let pollBusy = false;

  // ---------- 锁定 UI ----------

  function lockReason() {
    if (bridgeOffline) return "offline";
    if (credits <= 0) return "no_credit";
    return "";
  }

  function setVideosHidden(hidden) {
    if (hidden && !document.getElementById(LOCK_STYLE_ID)) {
      const style = document.createElement("style");
      style.id = LOCK_STYLE_ID;
      style.textContent = "." + LOCK_CLASS + " video{visibility:hidden!important;opacity:0!important;}";
      (document.head || document.documentElement).appendChild(style);
    }
    document.documentElement.classList.toggle(LOCK_CLASS, hidden);
  }

  function updateOverlayText() {
    if (!overlay) return;
    const reason = lockReason();
    let title = "可刷次数已用完";
    let msg = "在 TaskLoot 完成任务，或在老虎机抽到点数后再来";
    let foot = "老虎机点数 1 点 = 1 次滑动<br>每天 00:00 清零，当天不用作废";
    if (reason === "offline") {
      title = "无法连接 TaskLoot";
      msg = "本地桥接未响应，请确认 TaskLoot 正在运行";
      foot = "连接恢复后自动解锁";
    }
    const t = overlay.querySelector(".dy-lock-title");
    const m = overlay.querySelector(".dy-lock-msg");
    const f = overlay.querySelector(".dy-lock-foot");
    if (t) t.textContent = title;
    if (m) m.textContent = msg;
    if (f) f.innerHTML = foot;
  }

  function ensureOverlay() {
    setVideosHidden(true);
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.id = OVERLAY_ID;
      const inner = document.createElement("div");
      inner.innerHTML =
        '<div style="font-size:52px;margin-bottom:16px;">&#128274;</div>' +
        '<div class="dy-lock-title" style="font-size:22px;font-weight:700;margin-bottom:10px;">可刷次数已用完</div>' +
        '<div class="dy-lock-msg" style="font-size:15px;color:rgba(255,255,255,.85);margin-bottom:14px;line-height:1.6;"></div>' +
        '<div class="dy-lock-foot" style="font-size:12px;color:rgba(255,255,255,.5);line-height:1.7;">老虎机点数 1 点 = 1 次滑动<br>每天 00:00 清零，当天不用作废</div>';
      overlay.appendChild(inner);
      overlay.style.cssText =
        "position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;" +
        "background:#000;color:#fff;text-align:center;pointer-events:auto;" +
        "touch-action:none;overscroll-behavior:contain;" +
        "font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;";
      inner.style.cssText = "padding:0 40px;";
      document.documentElement.appendChild(overlay);
    }
    updateOverlayText();
    locked = true;
    enableBlocking();
    freezeVideos();
    exitImmersive();
  }

  function removeOverlay() {
    if (!overlay && !locked) return;
    if (overlay) { overlay.remove(); overlay = null; }
    locked = false;
    setVideosHidden(false);
    disableBlocking();
    thawVideos();
    applySpeedToVideos();
  }

  function updateBadge() {
    try {
      if (!stateKnown || locked) {
        if (badge) badge.style.display = "none";
        return;
      }
      if (!badge) {
        badge = document.createElement("div");
        badge.id = BADGE_ID;
        badge.style.cssText =
          "position:fixed;top:12px;right:16px;z-index:2147483646;" +
          "padding:6px 12px;border-radius:999px;background:rgba(0,0,0,.55);" +
          "color:rgba(255,255,255,.9);font:12px/1.4 -apple-system,'PingFang SC','Microsoft YaHei',sans-serif;" +
          "pointer-events:none;user-select:none;white-space:nowrap;";
        document.documentElement.appendChild(badge);
      }
      badge.style.display = "block";
      badge.textContent = "剩余可刷 " + credits + " 次 · 今日已刷 " + usedToday + " 条";
    } catch (_) {}
  }

  function updateSpeedButton() {
    try {
      if (!stateKnown || locked) {
        if (speedBtn) speedBtn.style.display = "none";
        return;
      }
      if (!speedBtn) {
        speedBtn = document.createElement("button");
        speedBtn.id = SPEED_BTN_ID;
        speedBtn.type = "button";
        speedBtn.title = "点击切换倍速（1x / 3x / 4x）";
        speedBtn.style.cssText =
          "position:fixed;top:46px;right:16px;z-index:2147483646;" +
          "padding:6px 12px;border:1px solid rgba(255,255,255,.22);border-radius:999px;" +
          "background:rgba(0,0,0,.65);color:#fff;cursor:pointer;pointer-events:auto;" +
          "font:12px/1.4 -apple-system,'PingFang SC','Microsoft YaHei',sans-serif;" +
          "user-select:none;white-space:nowrap;touch-action:manipulation;";
        speedBtn.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          if (locked || lockReason()) return;
          cycleSpeed();
        });
        document.documentElement.appendChild(speedBtn);
      }
      speedBtn.style.display = "block";
      speedBtn.textContent = "倍速 " + speedRate + "x";
    } catch (_) {}
  }

  function applySpeedToVideos() {
    if (locked) return;
    document.querySelectorAll("video").forEach(function (v) {
      try {
        if (Math.abs(v.playbackRate - speedRate) > 0.01) v.playbackRate = speedRate;
        if (Math.abs(v.defaultPlaybackRate - speedRate) > 0.01) v.defaultPlaybackRate = speedRate;
      } catch (_) {}
    });
  }

  function loadSpeed() {
    try {
      const saved = Number(window.localStorage.getItem(SPEED_KEY));
      if (SPEEDS.indexOf(saved) >= 0) speedRate = saved;
    } catch (_) {}
  }

  function cycleSpeed() {
    const idx = SPEEDS.indexOf(speedRate);
    speedRate = SPEEDS[(idx + 1) % SPEEDS.length];
    try { window.localStorage.setItem(SPEED_KEY, String(speedRate)); } catch (_) {}
    applySpeedToVideos();
    updateSpeedButton();
  }

  function renderLock() {
    if (lockReason()) ensureOverlay();
    else removeOverlay();
    updateBadge();
    updateSpeedButton();
  }

  function blockHandler(e) { e.preventDefault(); e.stopPropagation(); return false; }
  function enableBlocking() { blockedEvents.forEach((ev) => document.addEventListener(ev, blockHandler, { capture: true, passive: false })); }
  function disableBlocking() { blockedEvents.forEach((ev) => document.removeEventListener(ev, blockHandler, { capture: true })); }

  // ---------- 视频冻结 ----------

  function freezeVideos() {
    document.querySelectorAll("video").forEach((v) => {
      if (!frozen.has(v)) frozen.set(v, { muted: v.muted, wasPlaying: !v.paused });
      v.muted = true;
      if (!v.paused) { try { v.pause(); } catch (_) {} }
    });
  }

  function thawVideos() {
    const cur = getCurrentVideo();
    const curInfo = cur ? frozen.get(cur) : null;
    frozen.forEach((info, v) => { if (v.isConnected) { try { v.muted = info.muted; } catch (_) {} } });
    frozen.clear();
    if (!cur || !cur.isConnected) return;
    if (curInfo && curInfo.wasPlaying === false) return;
    try { const p = cur.play(); if (p && p.catch) p.catch(() => {}); } catch (_) {}
  }

  function exitImmersive() {
    try { if (document.fullscreenElement && document.exitFullscreen) { const p = document.exitFullscreen(); if (p && p.catch) p.catch(() => {}); } } catch (_) {}
    try { if (document.pictureInPictureElement && document.exitPictureInPicture) { const p = document.exitPictureInPicture(); if (p && p.catch) p.catch(() => {}); } } catch (_) {}
  }

  // ---------- 滑动检测 ----------

  // 抖音网页版是“上一条/当前/下一条”三槽位沉浸式滑动：
  // 顶部最靠近视口顶部的可见视频就是正在看的这一条。
  function getCurrentVideo() {
    const vids = document.querySelectorAll("video");
    const vh = window.innerHeight || document.documentElement.clientHeight;
    let best = null;
    let bestDist = Infinity;
    vids.forEach((v) => {
      const r = v.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return;
      const top = r.top;
      if (top < -vh || top > vh) return;
      const dist = Math.abs(top);
      if (dist < bestDist) { bestDist = dist; best = v; }
    });
    return best;
  }

  function evaluate() {
    const v = getCurrentVideo();
    if (!v) return;
    const src = v.currentSrc || v.src || "";
    if (!src) return; // 还没拿到真实源，等 loaded 后再判定
    if (v === lastElem && src === lastSrc) return;
    lastElem = v;
    lastSrc = src;
    if (!initialized) {
      // 第一条视频（或刷新后看到的第一条）只作为基准，不扣次
      initialized = true;
      return;
    }
    onSwipe();
  }

  function scheduleEvaluate() {
    lastScrollAt = Date.now();
    if (scrollTimer) clearTimeout(scrollTimer);
    scrollTimer = setTimeout(evaluate, 300);
  }

  function scheduleMutationEvaluate() {
    if (mutationTimer) clearTimeout(mutationTimer);
    mutationTimer = setTimeout(evaluate, 300);
  }

  // ---------- 额度状态 ----------

  function applyState(d) {
    if (!d || typeof d !== "object") return;
    const pendingRaw = (d.pending !== undefined && d.pending !== null) ? d.pending : d.remaining;
    const n = Number(pendingRaw);
    if (Number.isFinite(n)) credits = Math.max(0, n);
    const u = Number(d.used_today);
    if (Number.isFinite(u)) usedToday = Math.max(0, u);
    stateKnown = true;
    bridgeOffline = false;
    renderLock();
  }

  async function refreshState() {
    if (!bridge || pollBusy) return;
    if (document.visibilityState === "hidden") return;
    pollBusy = true;
    try {
      const d = await bridge.getState();
      applyState(d);
    } catch (e) {
      bridgeOffline = true;
      renderLock();
    } finally {
      pollBusy = false;
    }
  }

  async function onSwipe() {
    if (pendingConsume) return;
    if (!bridge) {
      bridgeOffline = true;
      renderLock();
      return;
    }
    if (lockReason()) { renderLock(); return; }
    pendingConsume = true;
    try {
      const vid = "v-" + Date.now().toString(36) + "-" + (++viewSeq);
      const d = await bridge.consume(vid);
      applyState(d);
    } catch (e) {
      bridgeOffline = true;
      renderLock();
    } finally {
      pendingConsume = false;
    }
  }

  // ---------- 桥接初始化 ----------

  let bridgeWait = 0;

  function initBridge() {
    if (bridge) return;
    const api = window.pywebview && window.pywebview.api;
    if (api && typeof api.getState === "function" && typeof api.consume === "function") {
      bridge = api;
      refreshState();
      setTimeout(evaluate, 300); // 建立首条基准
      return;
    }
    bridgeWait++;
    if (bridgeWait > 50) {
      // 5 秒仍拿不到额度接口：保守锁屏
      bridgeOffline = true;
      renderLock();
    }
    setTimeout(initBridge, 100);
  }

  setInterval(refreshState, POLL_MS);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") refreshState();
  });

  // ---------- 监听 ----------

  document.addEventListener("scroll", scheduleEvaluate, { capture: true, passive: true });
  window.addEventListener("resize", scheduleEvaluate);
  window.addEventListener("scroll", scheduleEvaluate, { capture: true, passive: true });
  window.addEventListener("wheel", scheduleEvaluate, { capture: true, passive: true });
  window.addEventListener("touchend", scheduleEvaluate, { capture: true, passive: true });
  window.addEventListener("keydown", (e) => {
    if (["ArrowDown", "ArrowUp", "PageDown", "PageUp", " ", "Home", "End"].includes(e.key)) scheduleEvaluate();
  }, { capture: true });

  new MutationObserver(() => {
    if (locked) freezeVideos();
    if (Date.now() - lastScrollAt < 2000) scheduleMutationEvaluate();
  }).observe(document.documentElement || document.body, {
    childList: true, subtree: true, attributes: true, attributeFilter: ["src"]
  });

  // 锁死期间挡住站点自动续播（媒体事件不冒泡，但捕获阶段能收到）
  document.addEventListener("play", (e) => {
    const v = e.target;
    if (!locked || !v || v.tagName !== "VIDEO") return;
    if (!frozen.has(v)) frozen.set(v, { muted: v.muted, wasPlaying: true });
    v.muted = true;
    try { v.pause(); } catch (_) {}
  }, true);

  document.addEventListener("enterpictureinpicture", () => { if (locked) exitImmersive(); }, true);
  document.addEventListener("fullscreenchange", () => { if (locked) { exitImmersive(); freezeVideos(); } });

  // 倍速保持：抖音播放器重置速度或新视频开始播放时重新套用
  ["ratechange", "loadedmetadata", "play", "playing", "canplay"].forEach(function (ev) {
    document.addEventListener(ev, function () {
      if (!locked) applySpeedToVideos();
    }, true);
  });

  loadSpeed();
  applySpeedToVideos();

  setInterval(() => {
    if (locked) { freezeVideos(); return; }
    if (Date.now() - lastScrollAt >= 300) evaluate();
    applySpeedToVideos();
  }, 1000);

  initBridge();
})();
