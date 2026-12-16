// 注入抖音网页：检测"滑动一次"扣次，额度归零则全屏锁死
(function () {
  "use strict";

  const OVERLAY_ID = "dy-discipline-lock";
  const LOCK_CLASS = "dy-discipline-locked";
  const LOCK_STYLE_ID = "dy-discipline-lock-style";
  // 需要拦截的滚动/翻页事件（wheel=鼠标滚轮，touchmove=触屏，keydown=键盘翻页）
  const blockedEvents = ["wheel", "touchmove", "keydown"];

  // 本地桥接：Python 通过 HTTP 发放额度，插件轮询取走
  const POLL_URL = "http://127.0.0.1:8765/poll";
  const POLL_MS = 3000;      // 基础轮询间隔
  const POLL_MAX_MS = 60000; // 桥接服务不在时最长退避间隔

  let overlay = null;
  let initialized = false; // 是否已建立"首条基准"（首条不扣次）
  let lastElem = null;     // 当前槽位的 <video> 元素
  let lastSrc = "";        // 该视频的 src（含 blob），用于同元素换源时兜底判定
  let scrollTimer = null;  // 滚动停止后的防抖定时器
  let locked = false;      // 当前是否处于锁死状态
  const frozen = new Map(); // 锁死期间被暂停/静音的视频 -> { muted, wasPlaying }
  let mutationTimer = null; // DOM 变化后的防抖定时器
  let lastScrollAt = 0;    // 最近一次滚动时间，避免滚动中被周期兜底误判

  // ---------- 锁定 UI ----------

  function lockText(credits) {
    return credits > 0 ? "剩余 " + credits + " 次滑动" : "额度用完，去完成一个目标再来滑";
  }

  function setVideosHidden(hidden) {
    if (hidden && !document.getElementById(LOCK_STYLE_ID)) {
      const style = document.createElement("style");
      style.id = LOCK_STYLE_ID;
      style.textContent =
        "." + LOCK_CLASS + " video{visibility:hidden!important;opacity:0!important;}";
      (document.head || document.documentElement).appendChild(style);
    }
    document.documentElement.classList.toggle(LOCK_CLASS, hidden);
  }

  function ensureOverlay(credits) {
    setVideosHidden(true);
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.id = OVERLAY_ID;
      const inner = document.createElement("div");
      inner.innerHTML =
        '<div style="font-size:52px;margin-bottom:16px;">🔒</div>' +
        '<div style="font-size:22px;font-weight:700;margin-bottom:10px;">今日额度已用完</div>' +
        '<div class="dy-lock-msg" style="font-size:15px;color:rgba(255,255,255,.85);margin-bottom:14px;"></div>' +
        '<div style="font-size:12px;color:rgba(255,255,255,.5);line-height:1.7;">点右上角插件图标<br>完成一个目标，解锁 +1 次滑动</div>';
      overlay.appendChild(inner);
      overlay.style.cssText =
        "position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;" +
        "background:#000;color:#fff;text-align:center;pointer-events:auto;" +
        "touch-action:none;overscroll-behavior:contain;" +
        "font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;";
      inner.style.cssText = "padding:0 40px;";
      document.documentElement.appendChild(overlay);
    }
    const msg = overlay.querySelector(".dy-lock-msg");
    if (msg) msg.textContent = lockText(credits);
    locked = true;
    enableBlocking();
    freezeVideos();
    exitImmersive();
  }

  function removeOverlay() {
    if (!overlay && !locked) return; // 未锁定时不要误触发解冻
    if (overlay) {
      overlay.remove();
      overlay = null;
    }
    locked = false;
    setVideosHidden(false);
    disableBlocking();
    thawVideos();
  }

  function blockHandler(e) {
    e.preventDefault();
    e.stopPropagation();
    return false;
  }

  function enableBlocking() {
    blockedEvents.forEach((ev) =>
      document.addEventListener(ev, blockHandler, { capture: true, passive: false })
    );
  }

  function disableBlocking() {
    blockedEvents.forEach((ev) =>
      document.removeEventListener(ev, blockHandler, { capture: true })
    );
  }

  // ---------- 视频冻结 ----------

  // 暂停 + 静音所有视频（幂等，锁死期间可反复调用）
  function freezeVideos() {
    document.querySelectorAll("video").forEach((v) => {
      if (!frozen.has(v)) {
        frozen.set(v, { muted: v.muted, wasPlaying: !v.paused });
      }
      v.muted = true; // 先静音，保证立刻没声
      if (!v.paused) {
        try { v.pause(); } catch (_) {}
      }
    });
  }

  // 解锁：还原静音状态，只恢复锁前正在看的那一条
  function thawVideos() {
    const cur = getCurrentVideo();
    const curInfo = cur ? frozen.get(cur) : null;
    frozen.forEach((info, v) => {
      if (v.isConnected) {
        try { v.muted = info.muted; } catch (_) {}
      }
    });
    frozen.clear();
    if (!cur || !cur.isConnected) return;
    if (curInfo && curInfo.wasPlaying === false) return; // 锁前本来就没播，不替用户播
    try {
      const p = cur.play();
      if (p && typeof p.catch === "function") p.catch(() => {}); // 被自动播放策略拦下就算了
    } catch (_) {}
  }

  // 全屏 / 画中画不受遮罩 z-index 约束，锁死时主动退出
  function exitImmersive() {
    try {
      if (document.fullscreenElement && document.exitFullscreen) {
        const p = document.exitFullscreen();
        if (p && typeof p.catch === "function") p.catch(() => {});
      }
    } catch (_) {}
    try {
      if (document.pictureInPictureElement && document.exitPictureInPicture) {
        const p = document.exitPictureInPicture();
        if (p && typeof p.catch === "function") p.catch(() => {});
      }
    } catch (_) {}
  }

  // ---------- 滑动检测 ----------

  // 抖音网页版是"上一条/当前/下一条"三槽位沉浸式滑动，
  // 视频地址动态塞进 <video>（MSE/blob），没有 <a> 链接、没有稳定 id。
  // 因此用"当前槽位"判定：顶部最靠近视口顶部的可见视频，就是正在看的这一条。
  function getCurrentVideo() {
    const vids = document.querySelectorAll("video");
    const vh = window.innerHeight || document.documentElement.clientHeight;
    let best = null;
    let bestDist = Infinity;
    vids.forEach((v) => {
      const r = v.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return; // 未渲染/隐藏
      const top = r.top;
      if (top < -vh || top > vh) return; // 离视口太远
      const dist = Math.abs(top);
      if (dist < bestDist) {
        bestDist = dist;
        best = v;
      }
    });
    return best;
  }

  function evaluate() {
    const v = getCurrentVideo();
    if (!v) return;
    const src = v.currentSrc || v.src || "";
    // 三槽位循环复用：每次滑动"当前槽位"的元素会换；
    // 即使元素没换、src 变了也视为切换（双保险）
    if (v === lastElem && src === lastSrc) return;
    lastElem = v;
    lastSrc = src;
    onSwipe();
  }

  // 滚动过程连续触发，等滚动停下来再判定，避免一次滑动被重复计数
  function scheduleEvaluate() {
    lastScrollAt = Date.now();
    if (scrollTimer) clearTimeout(scrollTimer);
    scrollTimer = setTimeout(evaluate, 300);
  }

  function scheduleMutationEvaluate() {
    if (mutationTimer) clearTimeout(mutationTimer);
    mutationTimer = setTimeout(evaluate, 300);
  }

  async function onSwipe() {
    if (!initialized) {
      // 首条视频作为基准，不扣次
      initialized = true;
      return;
    }
    const next = await updateState((st) => {
      if (st.credits <= 0) return null; // 额度不足，只锁定不扣次
      return { credits: st.credits - 1 };
    });
    renderLock(next.credits);
  }

  function renderLock(credits) {
    if (credits <= 0) {
      ensureOverlay(credits);
    } else {
      removeOverlay();
    }
  }

  // ---------- Python 桥接 ----------

  let pollDelay = POLL_MS;
  let pollTimer = null;

  async function pollGrant() {
    pollTimer = null;
    if (document.visibilityState === "hidden") {
      schedulePoll(POLL_MS); // 页面隐藏时不请求，切回来再继续
      return;
    }
    try {
      const r = await fetch(POLL_URL, { cache: "no-store" });
      const d = await r.json();
      pollDelay = POLL_MS; // 成功，恢复正常节奏
      const n = d && d.pending > 0 ? d.pending : 0;
      if (n > 0) {
        const next = await updateState((st) => ({
          credits: st.credits + n,
          grantedToday: st.grantedToday + n,
        }));
        renderLock(next.credits);
      }
    } catch (e) {
      // 桥接服务未启动：指数退避，减少控制台刷屏
      pollDelay = Math.min(pollDelay * 2, POLL_MAX_MS);
    }
    schedulePoll(pollDelay);
  }

  function schedulePoll(delay) {
    if (pollTimer) return;
    pollTimer = setTimeout(pollGrant, delay);
  }

  schedulePoll(POLL_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      clearTimeout(pollTimer);
      pollTimer = null;
      pollDelay = POLL_MS;
      schedulePoll(POLL_MS);
    }
  });

  // ---------- 监听 ----------

  // 捕获任意可滚动容器的滚动事件（scroll 不冒泡，需用 capture）
  document.addEventListener("scroll", scheduleEvaluate, { capture: true, passive: true });
  window.addEventListener("resize", scheduleEvaluate);

  // 虚拟滚动会持续增删节点，用 MutationObserver 兜底补观测
  // （单独计时，不要占用滚动防抖，否则页面持续变化时滚动判定会被一直推迟）
  const mo = new MutationObserver(scheduleMutationEvaluate);
  mo.observe(document.body || document.documentElement, { childList: true, subtree: true });

  // 周期兜底（防止个别场景漏检）；滚动动作进行中不抢跑，交给防抖判定
  // 锁死时改为持续压住播放（虚拟滚动会新建 <video>，每秒补一次）
  setInterval(() => {
    if (locked) {
      freezeVideos();
      return;
    }
    if (Date.now() - lastScrollAt >= 300) evaluate();
  }, 1000);

  // 锁死期间挡住站点自动续播（媒体事件不冒泡，但捕获阶段能收到）
  document.addEventListener(
    "play",
    (e) => {
      const v = e.target;
      if (!locked || !v || v.tagName !== "VIDEO") return;
      if (!frozen.has(v)) frozen.set(v, { muted: v.muted, wasPlaying: true });
      v.muted = true;
      try { v.pause(); } catch (_) {}
    },
    true
  );

  // 画中画窗口不受遮罩 z-index 约束，锁死时直接退出
  document.addEventListener(
    "enterpictureinpicture",
    () => {
      if (locked) exitImmersive();
    },
    true
  );

  // 启动：先建立首条基准，再按当前额度决定是否锁定
  getState()
    .then((st) => {
      scheduleEvaluate();
      if (st.credits <= 0) {
        setTimeout(() => renderLock(st.credits), 800);
      }
    })
    .catch(() => {
      // 存储异常时兜底：直接锁屏，宁可锁住也不能放行
      setTimeout(() => renderLock(0), 800);
    });

  // popup 里"完成目标 +1"后，这里实时解锁
  try {
    onStorageChanged((changes, area) => {
      if (area !== "local" || !changes[STORE_KEY]) return;
      const st = changes[STORE_KEY].newValue;
      renderLock(st ? st.credits : 0);
    });
  } catch (e) {
    // 个别环境 onChanged 不可用，忽略（不影响弹窗手动解锁）
  }
})();
