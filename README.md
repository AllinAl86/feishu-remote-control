# 🦞 Feishu Remote Control for Antigravity

> 通过飞书（Lark）远程控制 [Antigravity](https://www.cursor.com/) AI 编程助手，实现手机端随时随地与 AI 对话、文件传输、自动化任务调度。

**这是一个经过个人日常高强度使用打磨的项目**，不是 demo 级别的概念验证——它是我每天 7×24 跑在生产环境的工具，经历了断网恢复、进程僵死、消息倒灌、多机冲突等各种真实场景的考验。

## 🤔 为什么做这个？——现有方案的痛点

市面上已经有不少远程控制 Cursor/Antigravity 的方案和自动同意插件，但在实际长时间使用中都碰到了一些问题：

### 远程控制方面

| 方案 | 问题 |
|------|------|
| **[Remoat](https://github.com/nicepkg/remoat)** | CDP 交互方案很棒（本项目的基础），但它走的是 **Telegram** 通道——在中国大陆需要翻墙，不适合日常稳定使用 |
| **[Porta](https://github.com/portal-labs-ai/porta-app)** 等 Web 方案 | 需要部署公网服务器或配置内网穿透，架构复杂；且没有现成的移动端通知和聊天交互体验 |

**飞书的优势**：
- 📲 **零部署**：飞书 WebSocket 长连接由飞书云端托管，不需要公网 IP、不需要 Nginx、不需要域名
- 🔔 **原生通知**：AI 回复直接推送到手机通知栏，和聊微信一样自然
- 💬 **聊天体验**：完整的对话历史、文件预览、图片查看，飞书 App 本身就是最好的 UI
- ⏰ **定时任务**：结合飞书的消息通道，可以轻松实现定时触发 AI 执行自动化任务

### 自动同意方面

目前 VS Code / Cursor 生态有多个 Auto-Accept 扩展：

| 扩展 | 问题 |
|------|------|
| [hasugoii.copilot-auto-accept](https://marketplace.visualstudio.com/items?itemName=hasugoii.copilot-auto-accept) | 依赖 VS Code 扩展 API，**IDE 版本更新后经常失效** |
| [pesosz.cursor-auto-accept](https://marketplace.visualstudio.com/items?itemName=pesosz.cursor-auto-accept) | 同上，且按钮检测逻辑不够全面 |
| [yazanbaker.vscode-auto-accept](https://marketplace.visualstudio.com/items?itemName=yazanbaker.vscode-auto-accept) | 扩展沙箱限制，无法可靠操作 DOM |

**核心问题**：这些方案都是以 **VS Code 扩展** 形式运行，依赖 IDE 的扩展宿主环境。每次 Cursor / Antigravity 版本更新，扩展 API 或 DOM 结构一变，插件就可能失效，需要等作者适配——而你的无人值守工作流已经中断了。

**本项目的方案**：`auto_accept_cdp.py` 是一个 **独立的 Python 进程**，通过 CDP 直接操作浏览器 DOM，不依赖任何扩展 API。综合了上述 3 个插件的按钮检测逻辑，加上 diff 保护、重试熔断等安全机制。IDE 更新只要没改 CDP 协议（几乎不会），自动同意就能继续工作。

## ✨ 功能亮点

| 功能 | 说明 |
|------|------|
| 📱 **远程对话** | 手机飞书发消息 → AI 处理 → 自动回复到飞书 |
| 📎 **文件收发** | 双向文件传输（图片、文档、代码等） |
| ⏰ **定时任务** | 可视化管理，支持每日/工作日/指定星期/月度触发 |
| 🤖 **自动同意** | 独立进程通过 CDP 自动点击确认按钮，不受 IDE 版本更新影响 |
| 📊 **实时监控** | Web 状态大屏 + 系统托盘图标，随时掌握系统状态 |
| 🐕 **看门狗守护** | 进程挂了自动重启，三重保险确保 7×24 运行 |

## 🏗️ 架构

```
手机飞书 → 飞书云端 → WebSocket → feishu_remote.py
                                        ↓
                            消息 + 回复模板 → CDP → Antigravity
                                                          ↓
                                                AI 处理任务 → 写入临时文件
                                                          ↓
手机飞书 ← 飞书 API ← send_file.py ← AI 自主调用
```

**核心技术**：通过 Chrome DevTools Protocol (CDP) 与 Antigravity 交互，复用 IDE 的 `--remote-debugging-port` 能力。

## 📋 项目文件

| 文件 | 说明 |
|------|------|
| `feishu_remote.py` | 主程序：飞书 WS 接收 → CDP 注入 → 等待完成 → 飞书回复 |
| `feishu_dashboard.py` | Web 状态大屏（端口 8990），暗色主题实时监控面板 |
| `auto_accept_cdp.py` | 自动同意脚本：CDP 注入 JS 自动点击确认按钮 |
| `watchdog_feishu.py` | 看门狗：心跳检测，超时自动重启所有进程 |
| `send_file.py` | 飞书文件发送工具（附件/文本分段/自动转 HTML） |
| `md2html.py` | Markdown → 手机端适配 HTML 转换器 |
| `feishu_tray.py` | Windows 系统托盘图标（状态变色 + 气泡通知） |

## 🚀 快速开始

### 1. 前提条件

- **Python 3.10+**
- **Antigravity（或 Cursor）** 以 CDP 模式启动：
  ```bash
  Antigravity --remote-debugging-port=9222
  ```
- **飞书自建应用**（需开通以下权限）：
  - `im:message:send_as_bot` — 机器人发消息
  - `im:message` — 接收消息事件
  - `im:file` — 上传/下载文件
  - `contact:user.id:readonly` — 查询用户 ID

### 2. 安装依赖

```bash
pip install -r requirements.txt
```

### 3. 配置环境变量

复制 `.env.example` 为 `.env`，填入你的凭证：

```bash
cp .env.example .env
# 编辑 .env 填入你的飞书 App ID、App Secret 等
```

或直接设置系统环境变量：

```bash
set FEISHU_APP_ID=your_app_id
set FEISHU_APP_SECRET=your_app_secret
set FEISHU_USER_OPEN_ID=your_open_id
```

### 4. 启动

```bash
# 方式一：直接启动主程序
python feishu_remote.py

# 方式二（推荐）：通过看门狗启动（自动守护所有进程）
python watchdog_feishu.py
```

看门狗会自动启动并守护：
- `feishu_remote.py` — 主程序
- `feishu_dashboard.py` — Web 状态大屏
- `auto_accept_cdp.py` — 自动同意脚本

### 5. 使用

在飞书中找到你的 Bot，直接发消息即可远程控制 Antigravity。

## 📟 命令列表

| 命令 | 说明 |
|------|------|
| `/new` · `/新建` | 新建聊天 |
| `/stop` · `/停止` | 停止 AI 生成 + 清空队列 |
| `/screenshot` · `/截图` | 截取 IDE 当前页面 |
| `/mode [fast\|plan]` | 查看/切换执行模式 |
| `/model <名称>` | 切换 AI 模型 |
| `/progress` · `/进度` | ⚡ 实时查看任务进度 |
| `/explain` · `/解释` | 分析对话步骤（通过 Poe API） |
| `/status` · `/状态` | ⚡ 查看连接状态 |
| `/ping` · `/测试` | ⚡ 连通性测试 |
| `/kill` · `/关闭` | ⚡ 关闭 Antigravity |
| `/restart` · `/重启` | ⚡ 重启 Antigravity |
| `/reconnect` · `/重连` | 重连 CDP |
| `/help` · `/帮助` | 显示帮助 |

> ⚡ 标记的命令可在 AI 工作时并行执行，无需等待。

## 📊 状态监控大屏

启动后访问 `http://127.0.0.1:8990`，功能包括：

- 🖥️ 主机名 & 运行时长
- 🔌 CDP / 飞书 WebSocket 连接状态
- 📦 消息队列积压数
- 🤖 自动同意统计（点击次数、最近操作记录）
- 📋 实时日志滚动
- ⏰ 定时任务可视化编辑（CRUD + Toggle 开关）
- 💓 心跳健康监测

## 🤖 自动同意系统

独立进程 `auto_accept_cdp.py` 综合 3 个开源插件的检测逻辑：

**支持的按钮**：`run` · `accept` · `allow` · `always allow` · `continue` · `retry` · `confirm` · `yes` 等

**安全保护**：
- ✅ Diff 编辑器排除（不误点 accept changes）
- ✅ 命令面板/自动补全排除
- ✅ 拒绝类按钮保护（skip/cancel/close 永不点击）
- ✅ 重试熔断器（60 秒内最多 3 次 retry）
- ✅ 词边界检查（防止文件名误匹配）

## ⏰ 定时任务

支持通过 Web 看板或 `/schedule` 命令管理自动化任务。配置示例见 `scheduled_tasks.example.json`。

触发规则：
- `每天` — 无额外字段
- `工作日` — `"weekdays": [0,1,2,3,4]`
- `指定星期` — `"weekday": 5`（0=周一, 6=周日）
- `每月指定日` — `"monthday": 25`

## 🔧 技术要点

### 双模式回复

| 模式 | 机制 | 优势 |
|------|------|------|
| **模板模式**（默认） | AI 主动调用 `send_file.py` 发送回复 | 精准度 100%，不受 DOM 变化影响 |
| **DOM 模式**（兜底） | 轮询 DOM 提取 AI 回复文本 | 无需 AI 配合，通用性强 |

### 三重保险架构

```
feishu_remote.py 自重连
    ↓ 失败
watchdog_feishu.py 心跳检测 → 自动杀进程重启
    ↓ 看门狗也挂了
feishu_tray.py 托盘监控 → 自动拉起看门狗
```

### 消息防倒灌

基于飞书原生 `create_time` 时间戳，自动丢弃超过 120 秒的历史消息，防止断网重连后消息倒灌。

## 📦 飞书应用配置指南

1. 登录 [飞书开放平台](https://open.feishu.cn/)
2. 创建自建应用
3. 添加「机器人」能力
4. 配置权限（见上方前提条件）
5. 订阅事件：`im.message.receive_v1`
6. 获取 App ID 和 App Secret
7. 通过通讯录 API 获取目标用户的 Open ID
8. 填入环境变量

## 📄 License

MIT License

## 🤝 Contributing and maintenance

- Read [SECURITY.md](SECURITY.md) before reporting a vulnerability. Do not include credentials, user identifiers, chat records, or runtime logs in a public issue.
- See [CHANGELOG.md](CHANGELOG.md) for release history.
- Use the supplied bug report and feature request templates when opening an issue.
- The project uses Codex to assist with PR review, focused test generation, documentation maintenance, and release preparation. See [docs/CODEX_FOR_OSS.md](docs/CODEX_FOR_OSS.md).

### Local checks

```bash
python -m unittest discover -s tests -v
```

The GitHub Actions workflow runs the same public-repository check on pushes and pull requests.

## 🙏 致谢

- [Remoat](https://github.com/nicepkg/remoat) — CDP 交互方案参考
- [lark-oapi](https://github.com/larksuite/oapi-sdk-python) — 飞书 SDK
- Auto-accept 逻辑参考了多个开源 VS Code 扩展的实现
