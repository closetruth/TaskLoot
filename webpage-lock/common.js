// 跨浏览器存储封装：统一走 chrome.* 回调 API，Firefox / Chrome / Edge 均支持
"use strict";

const STORE_KEY = "dyLockState";

// 今日日期，形如 2026-12-14
function todayStr() {
  const d = new Date();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return d.getFullYear() + "-" + m + "-" + day;
}

function storageGet(key) {
  return new Promise((resolve) => {
    let ret;
    try {
      ret = chrome.storage.local.get(key);
    } catch (e) {
      ret = undefined;
    }
    if (ret && typeof ret.then === "function") {
      // Firefox：storage.get 返回 Promise
      ret.then((res) => resolve(res || {}));
      return;
    }
    // Chrome / Edge：回调风格
    chrome.storage.local.get(key, (res) => resolve(res || {}));
  });
}

function storageSet(obj) {
  return new Promise((resolve) => {
    let ret;
    try {
      ret = chrome.storage.local.set(obj);
    } catch (e) {
      ret = undefined;
    }
    if (ret && typeof ret.then === "function") {
      // Firefox：storage.set 返回 Promise
      ret.then(() => resolve());
      return;
    }
    // Chrome / Edge：回调风格
    chrome.storage.local.set(obj, () => resolve());
  });
}

function onStorageChanged(cb) {
  chrome.storage.onChanged.addListener(cb);
}

// 读取状态；跨天自动重置为 0 次（当天不用完作废）
async function getState() {
  const raw = await storageGet(STORE_KEY);
  let st = raw[STORE_KEY];
  if (!st || typeof st.credits !== "number" || st.date !== todayStr()) {
    st = { credits: 0, date: todayStr(), grantedToday: 0 };
    await storageSet({ [STORE_KEY]: st });
  }
  return st;
}

async function setState(patch) {
  const st = await getState();
  const merged = Object.assign({}, st, patch);
  merged.date = todayStr();
  await storageSet({ [STORE_KEY]: merged });
  return merged;
}

// 串行化"读-改-写"，避免滑动扣次与轮询发额度同时发生时互相覆盖。
// mutator 返回要合并的 patch；返回 null 表示不修改。
let stateQueue = Promise.resolve();
function updateState(mutator) {
  const task = stateQueue.then(async () => {
    const st = await getState();
    const patch = mutator(st);
    if (!patch) return st;
    return setState(patch);
  });
  stateQueue = task.then(
    () => {},
    () => {}
  );
  return task;
}