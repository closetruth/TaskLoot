// 弹窗逻辑：显示剩余次数，"完成目标 +1"，清零重来
"use strict";

async function render() {
  const st = await getState();
  document.getElementById("credits").textContent = st.credits;
  document.getElementById("granted").textContent = st.grantedToday;
}

document.getElementById("grantBtn").addEventListener("click", async () => {
  await updateState((st) => ({
    credits: st.credits + 1,
    grantedToday: st.grantedToday + 1,
  }));
  await render();
});

document.getElementById("resetBtn").addEventListener("click", async () => {
  await updateState(() => ({ credits: 0 }));
  await render();
});

render();