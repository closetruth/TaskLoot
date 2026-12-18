# 网页锁

一个用于自我管理的 Chrome / Edge 浏览器插件：在抖音网页版完成一个任务，解锁一次滑动；额度用完后显示纯黑锁屏，阻止继续刷视频。

> 本项目是个人自律工具，与抖音、字节跳动及浏览器厂商均无关联。

## 功能

- **滑动额度控制**：第一条视频不扣次数，之后每次切换到新视频扣 1 次。
- **额度归零锁定**：额度用完时显示纯黑全屏遮罩，视频不可见，并阻止滚轮、触摸和键盘翻页。
- **暂停与恢复**：锁定期间暂停并静音视频，解锁后恢复锁屏前的播放与静音状态。
- **弹窗查看**：只显示今日剩余次数和已解锁次数，不提供操作按钮。
- **本地自动发放**：通过本地桥接服务，让任意 Python 自律脚本在完成任务后自动增加额度。
- **每日重置**：跨天后额度自动清零，当天未使用的次数不累计。
- **状态持久化**：额度和今日解锁次数保存在浏览器本地存储中。

## 安装

### 从源码加载

1. 下载或克隆本仓库。
2. 打开 [chrome://extensions](chrome://extensions)，Edge 打开 [edge://extensions](edge://extensions)。
3. 开启右上角的「开发者模式」。
4. 点击「加载已解压的扩展程序」，选择本项目目录。
5. 打开 `https://www.douyin.com` 即可使用。

### 从发布包安装

如果仓库的 Releases 提供了 `.zip` 发布包：

1. 下载并解压发布包。
2. 按上面的「从源码加载」方式选择解压后的目录。

不建议从 GitHub 直接安装 `.crx`，因为 Chrome 通常会限制来自非官方扩展商店的 `.crx` 安装。

## 使用

### 弹窗

点击浏览器工具栏中的「网页锁」图标：

- **剩余滑动**：当前可用的滑动次数。
- **今日已解锁**：当天累计获得并消费后剩余的解锁计数，跨天重置。

弹窗不提供手动加额度或清零按钮；额度由本地桥接服务自动发放，打开弹窗时会随状态变化实时刷新。

### 自动发放额度

正常配合 TaskLoot 使用时不需要单独启动桥接：TaskLoot 启动时会自动运行内置桥接，在 `127.0.0.1:8765` 提供 `/poll`、`/state`、`/grant`，退出时一并关闭。只有不启动 TaskLoot、单独调试其它自律脚本时，才需要手动运行（仓库根目录）：

```bash
python webpage-lock/grant_bridge.py
```

服务需要保持运行。在自律代码中完成一个任务后，可以通过以下任一方式增加额度：

```bash
python webpage-lock/grant_bridge.py --grant
```

```python
import urllib.request

urllib.request.urlopen(
    urllib.request.Request("http://127.0.0.1:8765/grant", method="POST")
)
```

也可以带 JSON 请求体一次增加多次额度（`count` 为 1～20 的整数，空请求体等价于 `count=1`）：

```python
import json
import urllib.request

body = json.dumps({"count": 7}).encode("utf-8")
urllib.request.urlopen(
    urllib.request.Request(
        "http://127.0.0.1:8765/grant",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
)
```

```python
from grant_bridge import grant_swipe

grant_swipe()
```

插件每 3 秒轮询一次本地服务并领取待发放额度。服务未启动时采用指数退避，最长 60 秒重试一次。

TaskLoot 老虎机抽到点数时会调用这个接口：1 点对应 1 次滑动额度（三同点 1～20 点、两同点 1 点）。
待发放额度保存在 `%APPDATA%\TaskLoot\webpage_lock_pending.json`，TaskLoot 退出后未领取的额度仍会保留到下次。

## 工作流程

1. 插件读取浏览器本地保存的今日额度。
2. 页面初始化时，将当前视频作为第一条基准，不扣次数。
3. 检测到用户切换到新视频后扣 1 次。
4. 额度降到 0 时：
   - 显示纯黑全屏遮罩。
   - 隐藏页面中的所有视频。
   - 阻止 `wheel`、`touchmove` 和 `keydown` 事件。
   - 暂停并静音视频，退出全屏和画中画。
5. 通过本地桥接服务获得新额度后：
   - 移除锁屏遮罩。
   - 恢复视频显示。
   - 恢复锁屏前的播放状态。

## 本地桥接接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/poll` | 领取并清零全部待发放额度 |
| `GET` | `/state` | 查看当前待发放额度 |
| `POST` | `/grant` | 增加待发放额度；可选 JSON `{"count": N}`（1～20，默认 1） |

桥接服务只监听 `127.0.0.1:8765`，不会对局域网开放。

安全限制：

- `/grant` 会拒绝所有带浏览器 `Origin` 请求头的请求，防止网页私自给自己增加额度。
- 只有 `https://www.douyin.com` 可以跨域读取 `/poll`。
- 仅本地命令行、Python 脚本或其他未带 `Origin` 的本地程序可以调用 `/grant`。

## 隐私与权限

插件仅申请以下权限：

- `storage`：在浏览器本地保存额度和每日计数。
- `*://www.douyin.com/*`：在抖音网页中运行内容脚本。
- `http://127.0.0.1/*`、`http://localhost/*`：连接本机桥接服务。

插件不会：

- 收集或上传个人数据。
- 读取账号密码、Cookie 或浏览历史。
- 访问上述域名之外的网站。
- 向远程服务器发送统计数据。

## 项目结构

```text
.
├── manifest.json          # 浏览器插件清单
├── common.js              # 本地状态读写与跨天重置
├── content.js             # 抖音页面滑动检测、锁定和桥接轮询
├── popup.html             # 弹窗界面
├── popup.js               # 弹窗显示与状态刷新
├── grant_bridge.py        # 独立运行入口（TaskLoot 已内置桥接）
├── tests/
│   ├── common.test.js     # 状态与并发测试
│   ├── browser.test.js    # 浏览器功能测试入口
│   ├── test_bridge.py     # 桥接服务测试
│   └── browser/
│       └── lock_hide.html # 锁屏与视频隐藏测试页
└── README.md
```

## 测试

```bash
node tests/common.test.js
node tests/browser.test.js
python tests/test_bridge.py
```

`tests/browser.test.js` 需要本机安装 Chrome 或 Edge，会使用无界面浏览器加载本地测试页，验证锁屏纯黑、视频隐藏、解锁恢复和再次锁定。

## 已知限制

- 目前只适配抖音网页版 `https://www.douyin.com`。
- 抖音页面结构调整后，视频识别和滑动检测逻辑可能需要更新。
- 这是自我约束工具，不是不可绕过的系统级锁。用户仍然可以在浏览器中停用扩展、清除扩展数据或编辑脚本。
- 浏览器必须保持运行，本地桥接服务也必须保持启动，才能自动领取 Python 脚本发放的额度。

## 免责声明

本项目仅用于个人时间管理和自我约束。使用者应自行确认其使用方式符合当地法律法规及目标网站的服务条款。项目作者不对因使用本插件产生的账号、数据或服务影响承担责任。
