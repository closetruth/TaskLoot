// 弹窗逻辑：只显示剩余次数与今日已解锁，额度由桥接自动增加
"use strict";

async function render() {
  const st = await getState();
  document.getElementById("credits").textContent = st.credits;
  document.getElementById("granted").textContent = st.grantedToday;
}

try {
  onStorageChanged((changes, area) => {
    if (area === "local" && changes[STORE_KEY]) render();
  });
} catch (e) {
  // 个别环境 onChanged 不可用，保留打开时渲染
}

render();
