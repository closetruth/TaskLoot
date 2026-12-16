// 运行：node tests/common.test.js
"use strict";
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const commonSrc = fs.readFileSync(path.join(__dirname, "..", "common.js"), "utf8");

function makeContext(promiseStyle) {
  const store = {};
  const clone = (v) => JSON.parse(JSON.stringify(v));
  const local = {
    get(key, cb) {
      const res = {};
      if (key in store) res[key] = clone(store[key]);
      if (promiseStyle) return Promise.resolve(res);
      if (cb) cb(res);
    },
    set(obj, cb) {
      Object.assign(store, clone(obj));
      if (promiseStyle) return Promise.resolve();
      if (cb) cb();
    },
  };
  const ctx = {
    chrome: { storage: { local, onChanged: { addListener() {} } } },
    console,
    Promise,
    Date,
    Object,
  };
  vm.createContext(ctx);
  vm.runInContext(commonSrc, ctx);
  return { ctx, store };
}

(async () => {
  // 1) 初始状态 + 跨天重置
  {
    const { ctx, store } = makeContext(false);
    const st = await vm.runInContext("getState()", ctx);
    assert.strictEqual(st.credits, 0);
    assert.strictEqual(st.grantedToday, 0);
    store.dyLockState = { credits: 9, date: "2000-01-01", grantedToday: 9 };
    const reset = await vm.runInContext("getState()", ctx);
    assert.strictEqual(reset.credits, 0);
    assert.strictEqual(reset.grantedToday, 0);
  }

  // 2) 并发"读-改-写"不会丢更新（回调式存储）
  {
    const { ctx } = makeContext(false);
    await Promise.all(
      Array.from({ length: 50 }, () =>
        vm.runInContext(
          "updateState((st) => ({ credits: st.credits + 1, grantedToday: st.grantedToday + 1 }))",
          ctx
        )
      )
    );
    const st = await vm.runInContext("getState()", ctx);
    assert.strictEqual(st.credits, 50);
    assert.strictEqual(st.grantedToday, 50);
  }

  // 3) 滑动扣次与额度发放交错执行，结果正确
  {
    const { ctx } = makeContext(true);
    await vm.runInContext(
      "updateState(() => ({ credits: 1, grantedToday: 1 }))",
      ctx
    );
    const results = await Promise.all([
      vm.runInContext("updateState((st) => (st.credits > 0 ? { credits: st.credits - 1 } : null))", ctx),
      vm.runInContext("updateState((st) => ({ credits: st.credits + 1, grantedToday: st.grantedToday + 1 }))", ctx),
      vm.runInContext("updateState((st) => (st.credits > 0 ? { credits: st.credits - 1 } : null))", ctx),
    ]);
    assert.strictEqual(results.length, 3);
    const st = await vm.runInContext("getState()", ctx);
    // 按调用顺序串行执行：1 - 1 + 1 - 1 = 0
    assert.strictEqual(st.credits, 0);
    assert.strictEqual(st.grantedToday, 2);
  }

  // 4) mutator 返回 null 时不写入
  {
    const { ctx, store } = makeContext(false);
    await vm.runInContext("updateState(() => ({ credits: 3 }))", ctx);
    const before = JSON.stringify(store.dyLockState);
    const st = await vm.runInContext("updateState(() => null)", ctx);
    assert.strictEqual(st.credits, 3);
    assert.strictEqual(JSON.stringify(store.dyLockState), before);
  }

  console.log("common.test.js: all passed");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
