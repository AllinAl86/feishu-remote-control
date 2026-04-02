# -*- coding: utf-8 -*-
"""
飞书远程控制 Antigravity
通过飞书接收消息 → CDP 注入 Antigravity → 轮询提取回复 → 飞书发送回复
复用 Remoat 的 CDP 交互方式（Input.insertText + Input.dispatchKeyEvent）
"""
import json
import time
import http.client
import asyncio
import threading
import traceback
import subprocess
import tempfile
import os
import sys
import logging
from pathlib import Path

# 配置日志：同时输出到文件和控制台
_log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug.log")
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(message)s',
    datefmt='%H:%M:%S',
    handlers=[
        logging.FileHandler(_log_path, encoding='utf-8', mode='w'),
        logging.StreamHandler(sys.stdout)
    ]
)
_logger = logging.getLogger("feishu")
# 重定向 print 到 logger
_original_print = print
def print(*args, **kwargs):
    msg = ' '.join(str(a) for a in args)
    _logger.info(msg)
import websockets
import lark_oapi as lark
from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

# ===================== 配置 =====================
APP_ID = os.environ.get("FEISHU_APP_ID", "")
APP_SECRET = os.environ.get("FEISHU_APP_SECRET", "")
CDP_PORTS = [9000, 9222, 9223, 9333, 9444, 9555, 9666]  # 与 Remoat 一致
POLL_INTERVAL = 2.0       # 轮询间隔（秒）
MAX_WAIT_TIME = 600       # 最大等待回复时间（秒）
IDLE_TIMEOUT = 120        # 内容不再变化后的超时（秒）
MAX_MSG_LENGTH = 2000     # 飞书消息最大长度
PUSH_INTERVAL = 30        # 增量推送间隔（秒）
PUSH_MIN_CHARS = 500      # 增量推送最小新增字符数
NULL_RECONNECT_THRESHOLD = 20  # 连续返回 None 多少次触发重连
MAX_AUTO_RECONNECT = 2         # 单次轮询中最多自动重连次数
USE_TEMPLATE_MODE = True       # 是否启用模板模式（AI 主动发送到飞书）
REPLY_TMP_FILE = os.path.join(tempfile.gettempdir(), "feishu_reply_tmp.md")
SEND_FILE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "send_file.py")
POE_API_KEY = os.environ.get("POE_API_KEY", "")  # Poe API Key
POE_API_BASE = "https://api.poe.com/v1"
EXPLAIN_MODEL = "claude-3.7-sonnet"  # /explain 命令使用的模型
RECEIVED_FILES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "received_files")  # 接收文件保存目录
# Antigravity 可执行文件路径和启动参数（用于 /restart 命令）
ANTIGRAVITY_EXE_PATH = os.environ.get("ANTIGRAVITY_EXE_PATH", "")
ANTIGRAVITY_ARGS = ["--remote-debugging-port=9000"]
ANTIGRAVITY_WORKSPACE = os.environ.get("WORKSPACE_PATH", os.getcwd())  # 工作区路径，启动时自动打开
ANTIGRAVITY_RESTART_WAIT = 15  # 重启后等待 CDP 恢复的时间（秒）
ANTIGRAVITY_GRACEFUL_WAIT = 5  # 优雅关闭后等待数据持久化的时间（秒）
# 重启标志位：防止看门狗在 restart 过程中抢先重连
_restarting = False
# ===================== 飞书 WS 健康监控 =====================
# 用于检测飞书 WebSocket 主线程是否假死（子线程心跳持续但主线程卡死）
_feishu_ws_client = None          # lark.ws.Client 引用，供子线程检查 _conn 状态
_feishu_ws_last_event_time = 0.0  # 最近一次收到飞书消息的时间戳
_feishu_ws_dead_since = 0.0       # WS 首次被判定为死亡的时间戳（0 = 健康）
FEISHU_WS_IDLE_THRESHOLD = 600    # 飞书 WS 空闲超过此秒数 + _conn 为 None → 判定死亡
FEISHU_WS_FORCE_EXIT_AFTER = 300  # 确认死亡后等待此秒数仍无恢复 → os._exit(1) 自杀
# =============================================================
# 旁路命令：可绕过串行队列直接执行（只读操作，不影响 AI 正在进行的任务）
BYPASS_COMMANDS = {"progress", "进度", "screenshot", "截图", "status", "状态", "ping", "测试", "schedule", "定时", "任务", "kill", "关闭", "restart", "重启"}
# ===================== 定时任务配置 =====================
# 格式: {"time": "HH:MM", "message": "消息", "enabled": True/False, "name": "名称"}
# 可选 "weekday" 字段：0=周一, 1=周二, ..., 5=周六, 6=周日。不设则每天执行
# 可在运行时通过 /schedule 命令管理
SCHEDULED_TASKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scheduled_tasks.json")
DEFAULT_SCHEDULED_TASKS = [
    {"time": "21:00", "message": "扫描一下今天的所有聊天记录，看看有没有什么可以更新记忆的内容，更新完之后简单列一下更新了哪些内容", "enabled": True, "name": "每日记忆整理"},
    {"time": "20:00", "message": "现在执行每周系统回顾。请按照 /system-review 工作流的步骤执行：1. 扫描本周对话；2. 检查并更新 L1/L2/L3 记忆；3. 反思提炼（经验→原则、待确认问题更新、跨项目模式识别）；4. 生成结构化回顾报告发送到飞书；5. 等待用户反馈。", "enabled": True, "name": "每周系统回顾", "weekday": 5},
]
SCHEDULER_CHECK_INTERVAL = 30  # 调度器检查间隔（秒）
# 心跳文件：看门狗通过检查此文件的修改时间判断进程健康状态
HEARTBEAT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".heartbeat")
# ================================================

# ===================== 飞书远程回复模板 =====================
# 附加到每条飞书消息末尾，指示 AI 通过 send_file.py 主动回传结果
FEISHU_REPLY_TEMPLATE = f"""\n\n---\n📡 远程回复协议：本消息来自飞书远程通道。完成任务后请通过以下方式回复：\n1. 将最终回复写入文件 `{REPLY_TMP_FILE}`\n2. 执行: python "{SEND_FILE_SCRIPT}" "{REPLY_TMP_FILE}" --text\n3. 只发送最终结果，不含思考过程。\n4. 如果产生了文件（图片/Excel/Word等），先用 send_file.py 发送该文件，然后仍需将文字说明写入上述 md 文件并执行步骤2发送。\n5. 如果用户要求"发邮箱/发邮件/email"，使用邮件技能发送：powershell -ExecutionPolicy Bypass -File "path\\to\\your\\email\\script.ps1" -Path "文件路径"（MD文件会自动转Word附件）。\n6. ⚠️ 重要：必须遵守全局用户规则（path\\to\\your\\.cursorrules）。"""
# ============================================================

import re

# ===================== 思考内容过滤（Python 层兜底） =====================
# 正则模式：匹配 Antigravity AI 的 thinking/reasoning 内容块
_THINKING_PATTERNS = [
    # "Thinking for 5s\n\n<thinking content>" — 整块
    re.compile(r'^Think(?:ing|ed)\s+for\s+\d+s\s*\n', re.MULTILINE | re.IGNORECASE),
    # "Thought for 5s\n\n<thinking content>" — 整块
    re.compile(r'^Thought\s+for\s+\d+s\s*\n', re.MULTILINE | re.IGNORECASE),
]

def strip_thinking_content(text):
    """从文本中移除 AI 的 thinking/reasoning 内容块
    
    Antigravity (Claude Thinking 模型) 的思考内容格式：
    - 以 'Thinking for Xs' 或 'Thought for Xs' 开头
    - 后跟思考过程的详细文本
    - 思考内容结束后是正式回复
    
    策略：找到 thinking 标记位置，移除从该标记到下一个明显分隔符之间的内容
    """
    if not text:
        return text
    
    # 检查是否以 thinking 标记开头（最常见的情况）
    thinking_header = re.match(
        r'^(Think(?:ing|ed)|Thought)\s+for\s+\d+s\s*\n',
        text.strip(),
        re.IGNORECASE
    )
    if thinking_header:
        # 整个文本以 thinking 开头，需要找到实际回复的起始位置
        # 策略：thinking 内容通常是英文分析，正式回复通常以中文开始或有明显标记
        remaining = text.strip()[thinking_header.end():]
        # 如果剩余全是 thinking 内容（没有正式回复），返回空
        if not remaining.strip():
            return ''
        # thinking 内容已被完整包含，直接返回去除 thinking 头部后的文本
        # 但如果后续还有正式内容，我们需要更智能地判断
        return remaining.strip()
    
    # 检查文本中间是否包含 thinking 块（不太常见，但保险起见）
    for pattern in _THINKING_PATTERNS:
        match = pattern.search(text)
        if match:
            # 移除 thinking 标记行
            before = text[:match.start()].rstrip()
            after = text[match.end():].lstrip()
            text = (before + '\n\n' + after).strip() if before and after else (before or after).strip()
    
    return text

# 全局飞书客户端
lark_client = lark.Client.builder() \
    .app_id(APP_ID) \
    .app_secret(APP_SECRET) \
    .log_level(lark.LogLevel.INFO) \
    .build()


# ===================== CDP DOM 脚本（来自 Remoat） =====================

# 聊天输入框选择器
CHAT_INPUT_SELECTOR = 'div[role="textbox"]:not(.xterm-helper-textarea)'

# 查找新建聊天按钮
NEW_CHAT_BUTTON_SCRIPT = """(() => {
    const btn = document.querySelector('[data-tooltip-id="new-conversation-tooltip"]');
    if (!btn) return { found: false };
    const cursor = window.getComputedStyle(btn).cursor;
    const rect = btn.getBoundingClientRect();
    return {
        found: true,
        enabled: cursor === 'pointer',
        x: Math.round(rect.x + rect.width / 2),
        y: Math.round(rect.y + rect.height / 2),
    };
})()"""

# 获取聊天标题
GET_CHAT_TITLE_SCRIPT = """(() => {
    const panel = document.querySelector('.antigravity-agent-side-panel');
    if (!panel) return { title: '', hasActiveChat: false };
    const header = panel.querySelector('div[class*="border-b"]');
    if (!header) return { title: '', hasActiveChat: false };
    const titleEl = header.querySelector('div[class*="text-ellipsis"]');
    const title = titleEl ? (titleEl.textContent || '').trim() : '';
    const hasActiveChat = title.length > 0 && title !== 'Agent';
    return { title: title || '(Untitled)', hasActiveChat };
})()"""

# 聚焦聊天输入框
FOCUS_CHAT_INPUT_SCRIPT = f"""(() => {{
    const editors = Array.from(document.querySelectorAll('{CHAT_INPUT_SELECTOR}'));
    const visible = editors.filter(el => el.offsetParent !== null);
    const editor = visible[visible.length - 1];
    if (!editor) return {{ ok: false, error: '未找到输入框' }};
    editor.focus();
    return {{ ok: true }};
}})()"""

# 合并轮询脚本（直接照搬 Remoat 的 COMBINED_POLL，不做 clone）
# 一次 CDP 调用返回 { isGenerating, responseText }
COMBINED_POLL_SCRIPT = r"""(() => {
    var panel = document.querySelector('.antigravity-agent-side-panel');
    var scopes = [panel, document].filter(Boolean);

    // --- Stop button 检测（与 Remoat 完全一致） ---
    var isGenerating = false;
    for (var si = 0; si < scopes.length; si++) {
        var el = scopes[si].querySelector('[data-tooltip-id="input-send-button-cancel-tooltip"]');
        if (el) { isGenerating = true; break; }
    }
    if (!isGenerating) {
        var normalize = function(v) { return (v || '').toLowerCase().replace(/\s+/g, ' ').trim(); };
        var STOP_PATTERNS = [/^stop$/, /^stop generating$/, /^stop response$/];
        var isStopLabel = function(v) { var n = normalize(v); return n ? STOP_PATTERNS.some(function(re) { return re.test(n); }) : false; };
        for (var sj = 0; sj < scopes.length && !isGenerating; sj++) {
            var buttons = scopes[sj].querySelectorAll('button, [role="button"]');
            for (var bi = 0; bi < buttons.length; bi++) {
                var btn = buttons[bi];
                if ([btn.textContent || '', btn.getAttribute('aria-label') || '', btn.getAttribute('title') || ''].some(isStopLabel)) {
                    isGenerating = true; break;
                }
            }
        }
    }

    // --- 提取回复文本（与 Remoat RESPONSE_TEXT 完全一致，直接读 live DOM） ---
    var selectors = [
        { sel: '.rendered-markdown', score: 10 },
        { sel: '.leading-relaxed.select-text', score: 9 },
        { sel: '.flex.flex-col.gap-y-3', score: 8 },
        { sel: '[data-message-author-role="assistant"]', score: 7 },
        { sel: '[data-message-role="assistant"]', score: 6 },
        { sel: '[class*="assistant-message"]', score: 5 },
        { sel: '[class*="message-content"]', score: 4 },
        { sel: '[class*="markdown-body"]', score: 3 },
        { sel: '.prose', score: 2 }
    ];

    var looksLikeActivityLog = function(text) {
        var n = (text || '').trim().toLowerCase();
        if (!n) return false;
        var stripped = n.replace(/^[^a-z]+/i, '');
        if (/^(?:analy[sz]ing|reading|writing|running|searching|planning|thinking|processing|loading|executing|testing|debugging|fetching|connecting|creating|updating|deleting|installing|building|compiling|deploying|checking|scanning|parsing|resolving|downloading|uploading|analyzed|read|wrote|ran|created|updated|deleted|fetched|built|compiled|installed|resolved|downloaded|connected)\b/i.test(stripped) && n.length <= 220) return true;
        if (/^thought for\s/i.test(stripped) && n.length <= 500) return true;
        return false;
    };

    var looksLikeFeedbackFooter = function(text) {
        var n = (text || '').trim().toLowerCase().replace(/\s+/g, ' ');
        return n === 'good bad' || n === 'good' || n === 'bad';
    };

    var isInsideExcludedContainer = function(node) {
        if (node.closest('details')) return true;
        if (node.closest('[class*="feedback"], footer')) return true;
        if (node.closest('.notify-user-container')) return true;
        if (node.closest('[role="dialog"]')) return true;
        // 精确排除 thinking block：只排除包含 thinking 按钮的 .isolate 容器
        var isolateEl = node.closest('.isolate');
        if (isolateEl) {
            var tbtn = isolateEl.querySelector('button');
            if (tbtn && /thought\s+for|thinking\s+for/i.test((tbtn.textContent || '').trim())) return true;
        }
        // 排除 thinking toggle 按钮自身
        var thinkBtn = node.closest('button');
        if (thinkBtn && /thought\s+for|thinking\s+for/i.test((thinkBtn.textContent || '').trim()) && (thinkBtn.textContent || '').trim().length < 100) return true;
        return false;
    };

    var looksLikeToolOutput = function(text) {
        var first = (text || '').trim().split('\n')[0] || '';
        if (/^[a-z0-9._-]+\s*\/\s*[a-z0-9._-]+$/i.test(first)) return true;
        if (/^full output written to\b/i.test(first)) return true;
        return false;
    };

    // CSS 内容检测：防止 alert.css 等样式代码被当作 AI 回复
    var looksLikeCssBlock = function(text) {
        var n = (text || '').trim();
        if (!n) return false;
        var score = 0;
        if (/@media\s*\(/i.test(n)) score += 2;
        if (/--color-[a-z-]+\s*:/i.test(n)) score += 2;
        if (/\.markdown-alert/i.test(n)) score += 2;
        if (/border-left-color\s*:/i.test(n)) score++;
        if (/prefers-color-scheme/i.test(n)) score++;
        if (/\{[^}]*\{/i.test(n)) score++;
        if (/var\(--[a-z]/i.test(n)) score++;
        var propMatches = n.match(/[a-z-]+\s*:\s*[^;]+;/g);
        if (propMatches && propMatches.length >= 3) score += 2;
        return score >= 3;
    };

    // --- 只取最新回复（与 Remoat 一致：逆序遍历，取最后一个有效节点） ---
    // 关键改动：不再拼接所有节点（会包含历史消息），只取最新的那一个
    var findLatestResponse = function(selector) {
        for (var si = 0; si < scopes.length; si++) {
            var nodes = scopes[si].querySelectorAll(selector);
            // 逆序遍历，最后一个 = 最新的回复
            for (var ni = nodes.length - 1; ni >= 0; ni--) {
                var node = nodes[ni];
                if (!node) continue;
                if (isInsideExcludedContainer(node)) continue;
                var text = (node.innerText || node.textContent || '').replace(/\r/g, '').trim();
                if (!text || text.length < 2) continue;
                if (looksLikeActivityLog(text)) continue;
                if (looksLikeFeedbackFooter(text)) continue;
                if (looksLikeToolOutput(text)) continue;
                if (looksLikeCssBlock(text)) continue;
                return text;
            }
        }
        return null;
    };

    // 按优先级顺序取第一个有效结果（不再取最长，避免短回复被旧长回复覆盖）
    var selectorList = [
        '.leading-relaxed.select-text',
        '.rendered-markdown',
        '.flex.flex-col.gap-y-3',
        '[data-message-author-role="assistant"]',
        '[class*="message-content"]'
    ];
    var responseText = null;
    var bestSel = '';
    for (var ci = 0; ci < selectorList.length; ci++) {
        var found = findLatestResponse(selectorList[ci]);
        if (found) {
            responseText = found;
            bestSel = selectorList[ci];
            break;
        }
    }

    return { isGenerating: isGenerating, responseText: responseText, nodeCount: responseText ? 1 : 0, selector: bestSel };
})()"""

# 截图脚本（获取页面截图）
SCREENSHOT_SCRIPT = "document.title"

# ===================== 对话上下文提取脚本（/explain 命令用） =====================
# 提取当前对话中所有消息（用户 + AI）的文本内容
EXTRACT_CONVERSATION_SCRIPT = r"""(() => {
    var panel = document.querySelector('.antigravity-agent-side-panel');
    var scope = panel || document;
    
    // 查找所有消息容器
    var messages = [];
    
    // 策略1：通过 data-message-author-role 属性查找
    var roleNodes = scope.querySelectorAll('[data-message-author-role]');
    if (roleNodes.length > 0) {
        for (var i = 0; i < roleNodes.length; i++) {
            var node = roleNodes[i];
            var role = node.getAttribute('data-message-author-role');
            var text = (node.innerText || node.textContent || '').trim();
            if (text && text.length > 1) {
                messages.push({ role: role || 'unknown', text: text.substring(0, 3000) });
            }
        }
    }
    
    // 策略2：如果策略1没有结果，尝试通过常见的消息容器结构
    if (messages.length === 0) {
        // 查找用户消息（输入框上方的文本）
        var userMsgs = scope.querySelectorAll('[class*="user-message"], [class*="human-message"]');
        for (var j = 0; j < userMsgs.length; j++) {
            var ut = (userMsgs[j].innerText || '').trim();
            if (ut) messages.push({ role: 'user', text: ut.substring(0, 2000) });
        }
        // 查找 AI 回复
        var aiMsgs = scope.querySelectorAll('.leading-relaxed.select-text, .rendered-markdown');
        for (var k = 0; k < aiMsgs.length; k++) {
            var at = (aiMsgs[k].innerText || '').trim();
            if (at && at.length > 10) messages.push({ role: 'assistant', text: at.substring(0, 3000) });
        }
    }
    
    // 策略3：最后兜底——取整个面板的文本
    if (messages.length === 0) {
        var allText = (scope.innerText || '').trim();
        if (allText) {
            messages.push({ role: 'full_page', text: allText.substring(0, 8000) });
        }
    }
    
    return { messageCount: messages.length, messages: messages };
})()"""


def call_poe_api(conversation_text, model=None, system_prompt=None, user_prompt=None):
    """调用 Poe API 分析对话内容
    
    Args:
        conversation_text: 对话上下文文本
        model: 使用的模型（默认 EXPLAIN_MODEL）
        system_prompt: 自定义系统提示（默认使用步骤解释提示）
        user_prompt: 自定义用户提示（默认使用步骤解释提示）
    Returns:
        str: AI 生成的分析结果
    """
    from openai import OpenAI
    
    client = OpenAI(api_key=POE_API_KEY, base_url=POE_API_BASE)
    
    if not system_prompt:
        system_prompt = """你是一个任务步骤解释助手。用户会给你一段 AI 编程助手与用户的对话记录。

请你用简洁的中文，按时间顺序列出 AI 完成任务的每个步骤，每个步骤包含：
1. 步骤编号和简短标题
2. 做了什么（一句话描述）
3. 结果/结论（如果有的话）

要求：
- 用简洁的中文，适合手机阅读
- 每个步骤不超过 2 行
- 总结放在最后，一句话概括整个任务"""
    
    if not user_prompt:
        user_prompt = f"以下是对话记录，请解释每个步骤：\n\n{conversation_text}"
    
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            response = client.chat.completions.create(
                model=model or EXPLAIN_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                stream=False,
                max_tokens=2000,
                timeout=30
            )
            return response.choices[0].message.content
        except Exception as e:
            error_msg = str(e)[:200]
            if attempt < max_retries:
                print(f"  ⚠️ Poe API 第{attempt}次失败: {error_msg}，{2 * attempt}秒后重试...")
                time.sleep(2 * attempt)  # 递增等待：2s, 4s
            else:
                return f"❌ Poe API 调用失败（重试{max_retries}次）: {error_msg}"

# ===================== WebSocket 兼容性 =====================
def _ws_is_open(ws):
    """检查 websocket 连接是否仍然打开（兼容新旧版本）"""
    if ws is None:
        return False
    try:
        from websockets.protocol import State
        return ws.state == State.OPEN
    except (ImportError, AttributeError):
        pass
    try:
        return not ws.closed
    except AttributeError:
        pass
    return True


# ===================== CDP 控制器 =====================
class CdpController:
    """通过 CDP 协议控制 Antigravity（复用 Remoat 方式）"""

    def __init__(self):
        self.ws = None
        self.ws_url = None
        self.msg_id = 0
        self.contexts = []
        self._ws_lock = None  # asyncio.Lock，在 connect 时初始化

    def is_connected(self):
        return _ws_is_open(self.ws)

    def discover_target(self):
        """发现 Antigravity CDP 目标"""
        for port in CDP_PORTS:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                conn.request("GET", "/json/list")
                resp = conn.getresponse()
                data = json.loads(resp.read().decode())
                conn.close()
                for target in data:
                    if (target.get("type") == "page" and
                        target.get("webSocketDebuggerUrl") and
                        "workbench" in target.get("url", "") and
                        "Launchpad" not in target.get("title", "")):
                        self.ws_url = target["webSocketDebuggerUrl"]
                        print(f"  ✅ 找到 CDP 目标: {target.get('title', 'unknown')}")
                        return True
            except Exception:
                continue
        print("  ❌ 未找到 CDP 目标")
        return False

    async def connect(self):
        """连接到 CDP"""
        if not self.ws_url:
            if not self.discover_target():
                return False
        try:
            self.ws = await websockets.connect(
                self.ws_url, max_size=10*1024*1024, ping_interval=30, ping_timeout=10
            )
            self._ws_lock = asyncio.Lock()
            self._pending = {}  # msg_id → asyncio.Future，等待响应
            # 启动后台 reader 任务：持续消费 WebSocket 消息
            self._reader_task = asyncio.ensure_future(self._ws_reader())
            # 等待 reader 启动
            await asyncio.sleep(0.1)
            # 发送 Runtime.enable（后台 reader 会处理事件风暴）
            await self._call("Runtime.enable", {})
            await asyncio.sleep(2)  # 给足时间收集上下文
            print(f"  ✅ CDP 连接成功（收集到 {len(self.contexts)} 个上下文）")
            return True
        except Exception as e:
            print(f"  ❌ CDP 连接失败: {e}")
            return False

    async def _ws_reader(self):
        """后台任务：持续读取 WebSocket 消息，路由到事件处理或响应 Future"""
        try:
            async for raw in self.ws:
                data = json.loads(raw)
                # 事件消息：收集执行上下文
                if data.get("method") == "Runtime.executionContextCreated":
                    ctx = data["params"]["context"]
                    if ctx not in self.contexts:
                        self.contexts.append(ctx)
                    continue
                # 响应消息：通知等待中的 _call
                msg_id = data.get("id")
                if msg_id is not None and msg_id in self._pending:
                    self._pending[msg_id].set_result(data)
                # 其他事件消息直接丢弃
        except Exception as e:
            print(f"  ⚠️ WebSocket reader 异常: {e}")
            # 清理连接状态，让看门狗或后续操作知道 CDP 已断开
            try:
                if self.ws:
                    await self.ws.close()
            except Exception:
                pass
            self.ws = None
            self.ws_url = None
            self.contexts = []
            self._pending = {}
            print(f"  🔄 CDP 连接已清理，等待看门狗自动重连...")

    async def _call(self, method, params=None):
        """发送 CDP 命令并等待响应"""
        if not self.ws:
            raise Exception("CDP 未连接")
        self.msg_id += 1
        msg_id = self.msg_id
        # 创建 Future 等待响应
        future = asyncio.get_event_loop().create_future()
        self._pending[msg_id] = future
        try:
            await self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
            # 等待后台 reader 路由响应到 future
            data = await asyncio.wait_for(future, timeout=30)
            if data.get("error"):
                raise Exception(data["error"].get("message", str(data["error"])))
            return data.get("result")
        except asyncio.TimeoutError:
            print(f"    [_call] msg_id={msg_id} method={method} 超时 30s")
            raise
        finally:
            self._pending.pop(msg_id, None)

    async def _eval(self, expression):
        """在页面中执行 JavaScript 并返回值"""
        result = await self._call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True
        })
        if not result:
            return None
        # 检查是否有异常信息（如上下文被销毁）
        ex_details = result.get("exceptionDetails")
        if ex_details:
            ex_text = ex_details.get("text", "")
            print(f"    [_eval] ⚠️ JS 异常: {ex_text[:200]}")
            return None
        inner = result.get("result", {})
        # 如果返回的类型是 undefined，视为 None
        if inner.get("type") == "undefined":
            return None
        return inner.get("value")

    async def _eval_any_context(self, expression):
        """在任意上下文中执行脚本（像 Remoat 一样遍历）"""
        for ctx in self.contexts:
            try:
                result = await self._call("Runtime.evaluate", {
                    "expression": expression, "returnByValue": True, "contextId": ctx["id"]
                })
                value = result.get("result", {}).get("value")
                if value:
                    return value
            except Exception:
                continue
        # 兜底：不指定上下文
        return await self._eval(expression)

    # ============ 核心操作（与 Remoat 一致） ============

    async def inject_message(self, text):
        """注入消息到 Antigravity（Remoat 方式：focus → Ctrl+A → Backspace → insertText → Enter）"""
        # 1. 聚焦输入框
        result = await self._eval_any_context(FOCUS_CHAT_INPUT_SCRIPT)
        if not result or not result.get("ok"):
            return {"ok": False, "error": result.get("error", "聚焦失败") if result else "聚焦失败"}

        # 2. 清除现有内容（Ctrl+A → Backspace）
        await self._call("Input.dispatchKeyEvent", {
            "type": "keyDown", "key": "a", "code": "KeyA",
            "modifiers": 2, "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65
        })
        await self._call("Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "a", "code": "KeyA",
            "modifiers": 2, "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65
        })
        await self._call("Input.dispatchKeyEvent", {
            "type": "keyDown", "key": "Backspace", "code": "Backspace",
            "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8
        })
        await self._call("Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "Backspace", "code": "Backspace",
            "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8
        })
        await asyncio.sleep(0.05)

        # 3. 通过 CDP Input.insertText 插入文本
        await self._call("Input.insertText", {"text": text})
        await asyncio.sleep(0.2)

        # 4. 通过 Enter 键提交
        await self._call("Input.dispatchKeyEvent", {
            "type": "keyDown", "key": "Enter", "code": "Enter",
            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13
        })
        await self._call("Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "Enter", "code": "Enter",
            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13
        })

        print(f"  ✅ 消息已注入 ({len(text)} 字)")
        return {"ok": True}

    async def start_new_chat(self):
        """新建聊天（/new 命令）"""
        btn_state = await self._eval_any_context(NEW_CHAT_BUTTON_SCRIPT)
        if not btn_state or not btn_state.get("found"):
            return {"ok": False, "error": "未找到新建聊天按钮"}
        if not btn_state.get("enabled"):
            return {"ok": True, "message": "已经是空聊天"}

        x, y = btn_state["x"], btn_state["y"]
        await self._call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        await self._call("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1
        })
        await self._call("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1
        })
        await asyncio.sleep(1)
        return {"ok": True}

    async def get_chat_title(self):
        """获取当前聊天标题"""
        return await self._eval_any_context(GET_CHAT_TITLE_SCRIPT)

    async def take_screenshot(self):
        """截图"""
        result = await self._call("Page.captureScreenshot", {"format": "png", "quality": 80})
        if result and result.get("data"):
            return result["data"]  # base64 PNG
        return None

    # =================== Mode 切换（来自 Remoat） ===================

    async def get_current_mode(self):
        """获取当前执行模式（fast/plan）"""
        script = r"""(() => {
            var uiNameMap = { fast: "Fast", plan: "Planning" };
            var knownModes = Object.values(uiNameMap).map(function(n) { return n.toLowerCase(); });
            var reverseMap = {};
            Object.entries(uiNameMap).forEach(function(e) { reverseMap[e[1].toLowerCase()] = e[0]; });
            var allBtns = Array.from(document.querySelectorAll("button"));
            var visibleBtns = allBtns.filter(function(b) { return b.offsetParent !== null; });
            var modeToggleBtn = visibleBtns.find(function(b) {
                var text = (b.textContent || "").trim().toLowerCase();
                var hasChevron = b.querySelector("svg[class*='chevron']");
                return knownModes.some(function(m) { return text === m; }) && hasChevron;
            });
            if (!modeToggleBtn) return null;
            var currentModeText = (modeToggleBtn.textContent || "").trim().toLowerCase();
            return reverseMap[currentModeText] || null;
        })()"""
        return await self._eval_any_context(script)

    async def set_ui_mode(self, mode_name):
        """切换执行模式（fast/plan）"""
        import json
        safe_mode = json.dumps(mode_name)
        script = f"""(async () => {{
            var targetMode = {safe_mode};
            var targetModeLower = targetMode.toLowerCase();
            var uiNameMap = {{ fast: "Fast", plan: "Planning" }};
            var targetUiName = uiNameMap[targetModeLower] || targetMode;
            var targetUiNameLower = targetUiName.toLowerCase();
            var allBtns = Array.from(document.querySelectorAll("button"));
            var visibleBtns = allBtns.filter(function(b) {{ return b.offsetParent !== null; }});
            var knownModes = Object.values(uiNameMap).map(function(n) {{ return n.toLowerCase(); }});
            var modeToggleBtn = visibleBtns.find(function(b) {{
                var text = (b.textContent || "").trim().toLowerCase();
                var hasChevron = b.querySelector("svg[class*='chevron']");
                return knownModes.some(function(m) {{ return text === m; }}) && hasChevron;
            }});
            if (!modeToggleBtn) return {{ ok: false, error: "未找到模式切换按钮" }};
            var currentModeText = (modeToggleBtn.textContent || "").trim().toLowerCase();
            if (currentModeText === targetUiNameLower) return {{ ok: true, mode: targetUiName, alreadySelected: true }};
            modeToggleBtn.click();
            await new Promise(function(r) {{ setTimeout(r, 500); }});
            var dialogs = Array.from(document.querySelectorAll("[role='dialog']"));
            var visibleDialog = dialogs.find(function(d) {{
                var style = window.getComputedStyle(d);
                return style.visibility !== "hidden" && style.display !== "none";
            }});
            var modeOption = null;
            if (visibleDialog) {{
                var fontMediumEls = Array.from(visibleDialog.querySelectorAll(".font-medium"));
                var matchEl = fontMediumEls.find(function(el) {{
                    return (el.textContent || "").trim().toLowerCase() === targetUiNameLower;
                }});
                if (matchEl) modeOption = matchEl.closest("div.cursor-pointer") || matchEl.parentElement;
            }}
            if (!modeOption) {{
                var fallbackEls = Array.from(document.querySelectorAll("div[class*='cursor-pointer']")).filter(function(el) {{ return el.offsetParent !== null; }});
                modeOption = fallbackEls.find(function(el) {{
                    if (el === modeToggleBtn) return false;
                    var fm = el.querySelector(".font-medium");
                    return fm && (fm.textContent || "").trim().toLowerCase() === targetUiNameLower;
                }});
            }}
            if (modeOption) {{
                modeOption.click();
                await new Promise(function(r) {{ setTimeout(r, 500); }});
                return {{ ok: true, mode: targetUiName }};
            }}
            document.dispatchEvent(new KeyboardEvent("keydown", {{ key: "Escape", bubbles: true }}));
            return {{ ok: false, error: "下拉菜单中未找到模式 " + targetUiName }};
        }})()"""
        return await self._eval_any_context(script)

    # =================== Model 切换（来自 Remoat） ===================

    async def get_ui_models(self):
        """获取可用模型列表"""
        script = r"""(async () => {
            return Array.from(document.querySelectorAll('div.cursor-pointer'))
                .map(function(e) { return { text: (e.textContent || '').trim().replace(/New$/, ''), cls: e.className }; })
                .filter(function(e) { return e.cls.includes('px-2 py-1 flex items-center justify-between') || e.text.includes('Gemini') || e.text.includes('GPT') || e.text.includes('Claude'); })
                .map(function(e) { return e.text; })
                .filter(function(v, i, a) { return a.indexOf(v) === i; });
        })()"""
        result = await self._eval_any_context(script)
        return result if isinstance(result, list) else []

    async def get_current_model(self):
        """获取当前选中的模型"""
        script = r"""(() => {
            var item = Array.from(document.querySelectorAll('div.cursor-pointer'))
                .find(function(e) { return e.className.includes('px-2 py-1 flex items-center justify-between') && e.className.includes('bg-gray-500/20'); });
            return item ? (item.textContent || '').trim().replace(/New$/, '').trim() : null;
        })()"""
        return await self._eval_any_context(script)

    async def set_ui_model(self, model_name):
        """切换 AI 模型"""
        import json
        safe_model = json.dumps(model_name)
        script = f"""(async () => {{
            var targetModel = {safe_model};
            var modelItems = Array.from(document.querySelectorAll('div.cursor-pointer'))
                .filter(function(e) {{ return e.className.includes('px-2 py-1 flex items-center justify-between'); }});
            if (modelItems.length === 0) return {{ ok: false, error: "模型列表未打开，请先打开模型下拉菜单" }};
            var targetItem = modelItems.find(function(el) {{
                var text = (el.textContent || "").trim().replace(/New$/, "").trim();
                return text === targetModel || text.toLowerCase() === targetModel.toLowerCase();
            }});
            if (!targetItem) {{
                var available = modelItems.map(function(el) {{ return (el.textContent || "").trim().replace(/New$/, "").trim(); }}).join(", ");
                return {{ ok: false, error: "未找到模型 " + targetModel + "，可用: " + available }};
            }}
            if (targetItem.className.includes('bg-gray-500/20') && !targetItem.className.includes('hover:bg-gray-500/20'))
                return {{ ok: true, model: targetModel, alreadySelected: true }};
            targetItem.click();
            await new Promise(function(r) {{ setTimeout(r, 500); }});
            return {{ ok: true, model: targetModel }};
        }})()"""
        return await self._eval_any_context(script)

    async def capture_baseline(self):
        """捕获当前页面上的回复内容作为 baseline"""
        try:
            result = await self._eval(COMBINED_POLL_SCRIPT)
            if result and isinstance(result, dict):
                return result.get("responseText") or ""
        except Exception:
            pass
        return ""

    async def wait_for_completion(self, max_wait=MAX_WAIT_TIME):
        """只等待 AI 生成完成（检测 stop button 消失），不提取 DOM 内容
        
        模板模式专用：AI 会自己通过 send_file.py 发送回复，
        这里只需要知道什么时候结束。
        
        返回: True=正常完成, False=超时
        """
        print(f"  ⏳ 模板模式：等待 AI 完成任务... (超时={max_wait}s)")
        generation_started = False
        stop_gone_count = 0
        start_time = time.time()
        last_activity_time = time.time()
        poll_count = 0
        consecutive_none = 0
        reconnect_attempts = 0

        while time.time() - start_time < max_wait:
            await asyncio.sleep(POLL_INTERVAL)
            poll_count += 1
            try:
                result = await self._eval(COMBINED_POLL_SCRIPT)
                if not result or not isinstance(result, dict):
                    consecutive_none += 1
                    if consecutive_none >= NULL_RECONNECT_THRESHOLD and reconnect_attempts < MAX_AUTO_RECONNECT:
                        reconnect_attempts += 1
                        print(f"  🔄 连续 {consecutive_none} 次返回 None，尝试重连 CDP...")
                        old_ws = self.ws
                        self.ws = None
                        self.ws_url = None
                        self.contexts = []
                        if old_ws:
                            try:
                                await old_ws.close()
                            except Exception:
                                pass
                        if self.discover_target() and await self.connect():
                            consecutive_none = 0
                        else:
                            if reconnect_attempts >= MAX_AUTO_RECONNECT:
                                print(f"  ❌ CDP 重连失败，放弃等待")
                                return False
                    continue

                consecutive_none = 0
                is_generating = result.get("isGenerating", False)

                if is_generating:
                    generation_started = True
                    stop_gone_count = 0
                    last_activity_time = time.time()
                    if poll_count % 15 == 0:
                        elapsed = int(time.time() - start_time)
                        print(f"    [{elapsed}s] AI 仍在生成中...")

                # 完成判定：生成开始后 stop button 连续消失 5 次
                if generation_started and not is_generating:
                    stop_gone_count += 1
                    if stop_gone_count >= 5:
                        elapsed = int(time.time() - start_time)
                        print(f"  ✅ AI 任务完成（耗时 {elapsed}s）")
                        # 额外等待，让 AI 有时间执行 send_file.py
                        await asyncio.sleep(5)
                        return True

                # 空闲超时
                if generation_started and time.time() - last_activity_time > IDLE_TIMEOUT:
                    print(f"  ⏰ 空闲超时 ({IDLE_TIMEOUT}s)")
                    return True

            except Exception as e:
                print(f"  ⚠️ 等待轮询出错: {e}")
                continue

        print(f"  ⏰ 绝对超时 ({max_wait}s)")
        return True

    @staticmethod
    def _strip_baseline(content, baseline):
        """从完整内容中剥离 baseline，返回新增部分
        
        改进策略：
        1. 完全相等 → 无新内容
        2. content 以 baseline 开头 → 取后半段
        3. baseline 是 content 的子串 → 取子串后面的部分
        4. content 跟 baseline 有大段重叠 → 找最长公共前缀后取剩余
        5. 都不匹配 → content 就是全新的，直接返回
        """
        if not baseline or not content:
            return content or ""
        if content == baseline:
            return ""
        # 精确前缀匹配
        if content.startswith(baseline):
            return content[len(baseline):].strip()
        # baseline 是子串
        if baseline in content:
            idx = content.index(baseline)
            after = content[idx + len(baseline):].strip()
            if after:
                return after
        # 最长公共前缀匹配（处理 baseline 轻微变化的情况）
        min_len = min(len(content), len(baseline))
        common = 0
        for i in range(min_len):
            if content[i] == baseline[i]:
                common = i + 1
            else:
                break
        # 如果公共前缀超过 baseline 80%，认为是同一段内容的变体
        if common > len(baseline) * 0.8:
            return content[common:].strip()
        # 完全不匹配，说明是全新内容（可能新建了聊天或切换了选择器）
        return content

    async def poll_response(self, baseline_content="", max_wait=MAX_WAIT_TIME, on_progress=None):
        """轮询 Antigravity DOM 提取 AI 回复
        
        增量推送模式：
        - 每隔 PUSH_INTERVAL 秒或新增 PUSH_MIN_CHARS 字符时，调用 on_progress 推送
        - on_progress(new_text, sent_so_far) 接收新增文本和已发送长度
        - 即使提前结束，已推送的内容不会丢失
        """
        print(f"  ⏳ 等待 AI 回复... (baseline={len(baseline_content)}字, 超时={max_wait}s, 增量推送={'开' if on_progress else '关'})")
        last_content = ""
        generation_started = False
        stop_gone_count = 0
        start_time = time.time()
        last_change_time = time.time()
        # 增量推送状态
        pushed_length = 0  # 已推送的字符数（基于 stripped 内容）
        last_push_time = time.time()

        def _try_push(stripped_content, force=False):
            """尝试增量推送新内容到飞书"""
            nonlocal pushed_length, last_push_time
            if not on_progress or not stripped_content:
                return
            new_chars = len(stripped_content) - pushed_length
            now = time.time()
            time_elapsed = now - last_push_time
            # 满足推送条件：强制 / 新增超过阈值 / 超过时间间隔且有新内容
            if force or new_chars >= PUSH_MIN_CHARS or (time_elapsed >= PUSH_INTERVAL and new_chars > 50):
                on_progress(stripped_content, pushed_length)
                pushed_length = len(stripped_content)
                last_push_time = now

        poll_count = 0
        consecutive_none = 0  # 连续返回 None 的次数
        reconnect_attempts = 0  # 已进行的自动重连次数
        while time.time() - start_time < max_wait:
            await asyncio.sleep(POLL_INTERVAL)
            poll_count += 1
            print(f"    [poll #{poll_count}] 开始轮询...")
            try:
                result = await self._eval(COMBINED_POLL_SCRIPT)
                print(f"    [poll #{poll_count}] _eval 返回: type={type(result).__name__}, isGen={result.get('isGenerating') if isinstance(result,dict) else '?'}")
                if not result or not isinstance(result, dict):
                    consecutive_none += 1
                    # 连续返回 None 超过阈值，尝试自动重连 CDP
                    if consecutive_none >= NULL_RECONNECT_THRESHOLD and reconnect_attempts < MAX_AUTO_RECONNECT:
                        reconnect_attempts += 1
                        print(f"  🔄 连续 {consecutive_none} 次返回 None，尝试自动重连 CDP（第 {reconnect_attempts} 次）...")
                        try:
                            # 重新发现并连接 CDP
                            old_ws = self.ws
                            self.ws = None
                            self.ws_url = None
                            self.contexts = []
                            if old_ws:
                                try:
                                    await old_ws.close()
                                except Exception:
                                    pass
                            if self.discover_target() and await self.connect():
                                print(f"  ✅ CDP 自动重连成功，继续轮询")
                                consecutive_none = 0
                            else:
                                print(f"  ❌ CDP 自动重连失败")
                                if reconnect_attempts >= MAX_AUTO_RECONNECT:
                                    print(f"  ❌ 已达最大重连次数 {MAX_AUTO_RECONNECT}，放弃轮询")
                                    return None
                        except Exception as e:
                            print(f"  ❌ 重连异常: {e}")
                    continue

                # 拿到有效结果，重置连续 None 计数
                consecutive_none = 0

                is_generating = result.get("isGenerating", False)
                raw_content = result.get("responseText") or ""
                node_count = result.get("nodeCount", 0)

                # 记录是否曾经开始生成（无论 content 是否变化）
                if is_generating:
                    generation_started = True
                    stop_gone_count = 0
                    last_change_time = time.time()

                # 用 _strip_baseline 来计算新增内容
                content = raw_content
                stripped = self._strip_baseline(raw_content, baseline_content) if raw_content else ""

                # 如果 stripped 为空且 raw_content == baseline，说明还没有新内容
                if raw_content and baseline_content and not stripped:
                    if poll_count <= 3 or poll_count % 20 == 0:
                        print(f"    [poll #{poll_count}] 内容 = baseline ({len(raw_content)} 字, {node_count} 节点)，等待新内容...")
                    content = ""

                # 更新内容（基于 stripped 有新内容时）
                if stripped and stripped != self._strip_baseline(last_content, baseline_content):
                    last_content = raw_content
                    last_change_time = time.time()
                    stop_gone_count = 0
                    elapsed = int(time.time() - start_time)
                    print(f"    [{elapsed}s] 更新中 ({len(raw_content)} 字, stripped={len(stripped)} 字, {node_count} 节点)...")
                    # 增量推送
                    _try_push(stripped)
                elif content and content != last_content and not baseline_content:
                    # 无 baseline 时的简单模式
                    last_content = content
                    last_change_time = time.time()
                    stop_gone_count = 0

                # 完成判定：stop button 连续消失 5 次
                if generation_started and not is_generating:
                    stop_gone_count += 1
                    if stop_gone_count >= 5:
                        # 最终提取：多尝试几次，等 DOM 稳定
                        await asyncio.sleep(3)
                        for retry in range(3):
                            try:
                                final = await self._eval(COMBINED_POLL_SCRIPT)
                                if final and isinstance(final, dict):
                                    final_text = final.get("responseText") or ""
                                    final_stripped = self._strip_baseline(final_text, baseline_content)
                                    if final_stripped:
                                        last_content = final_text
                                        print(f"    最终提取成功 (retry={retry}, {len(final_stripped)} 字新内容)")
                                        break
                            except Exception:
                                pass
                            await asyncio.sleep(1)
                        
                        # 判断是否有新内容
                        final_stripped = self._strip_baseline(last_content, baseline_content) if last_content else ""
                        if final_stripped:
                            _try_push(final_stripped, force=True)
                            print(f"  ✅ 回复完成 ({len(last_content)} 字, stripped={len(final_stripped)} 字, 已推送 {pushed_length} 字)")
                            return last_content
                        else:
                            print(f"  ⚠️ 生成结束但未提取到新内容 (raw={len(last_content if last_content else '')} 字, baseline={len(baseline_content)} 字)")
                            # 如果 raw_content 比 baseline 长，可能内容在 baseline 中间
                            if last_content and len(last_content) > len(baseline_content):
                                diff_text = last_content[len(baseline_content):]
                                if diff_text.strip():
                                    print(f"  📝 发现尾部差异 ({len(diff_text)} 字)")
                                    _try_push(diff_text.strip(), force=True)
                                    return last_content
                            return None

                # 空闲超时检测
                idle_seconds = time.time() - last_change_time
                if generation_started and idle_seconds > IDLE_TIMEOUT and last_content:
                    # 超时前推送剩余内容
                    stripped = self._strip_baseline(last_content, baseline_content)
                    _try_push(stripped, force=True)
                    print(f"  ⏰ 空闲超时 ({int(idle_seconds)}s)，已推送 {pushed_length} 字")
                    return last_content

            except Exception as e:
                print(f"  ⚠️ 轮询出错: {e}")
                continue

        # 绝对超时前推送剩余
        if last_content and on_progress:
            stripped = self._strip_baseline(last_content, baseline_content)
            _try_push(stripped, force=True)
        print(f"  ⏰ 绝对超时 ({max_wait}s)，已推送 {pushed_length} 字")
        return last_content if last_content else None


# ===================== 飞书消息发送 =====================
def send_feishu_message(chat_id, text):
    """通过飞书 API 发送消息（自动分段）"""
    chunks = []
    while len(text) > MAX_MSG_LENGTH:
        cut_pos = text.rfind('\n', 0, MAX_MSG_LENGTH)
        if cut_pos <= 0:
            cut_pos = MAX_MSG_LENGTH
        chunks.append(text[:cut_pos])
        text = text[cut_pos:].lstrip('\n')
    if text:
        chunks.append(text)

    for i, chunk in enumerate(chunks):
        body = CreateMessageRequestBody.builder() \
            .receive_id(chat_id) \
            .msg_type("text") \
            .content(json.dumps({"text": chunk})) \
            .build()
        request = CreateMessageRequest.builder() \
            .receive_id_type("chat_id") \
            .request_body(body) \
            .build()
        response = lark_client.im.v1.message.create(request)
        if not response.success():
            print(f"  ⚠️ 飞书发送失败: {response.code} - {response.msg}")


def send_feishu_image(chat_id, image_base64):
    """通过飞书发送截图（先上传再发送）"""
    import base64
    import tempfile
    import os
    from lark_oapi.api.im.v1 import CreateImageRequest, CreateImageRequestBody

    # 解码 base64 保存临时文件
    img_data = base64.b64decode(image_base64)
    tmp_path = os.path.join(tempfile.gettempdir(), "ag_screenshot.png")
    with open(tmp_path, "wb") as f:
        f.write(img_data)

    # 上传图片
    with open(tmp_path, "rb") as f:
        body = CreateImageRequestBody.builder() \
            .image_type("message") \
            .image(f) \
            .build()
        request = CreateImageRequest.builder().request_body(body).build()
        response = lark_client.im.v1.image.create(request)

    if not response.success():
        send_feishu_message(chat_id, f"⚠️ 截图上传失败: {response.msg}")
        return

    image_key = response.data.image_key

    # 发送图片消息
    body = CreateMessageRequestBody.builder() \
        .receive_id(chat_id) \
        .msg_type("image") \
        .content(json.dumps({"image_key": image_key})) \
        .build()
    request = CreateMessageRequest.builder() \
        .receive_id_type("chat_id") \
        .request_body(body) \
        .build()
    lark_client.im.v1.message.create(request)
    os.remove(tmp_path)


def download_feishu_image(message_id, image_key):
    """从飞书消息中下载图片，返回本地保存路径
    
    注意：必须使用 GetMessageResourceRequest（消息资源 API），
    GetImageRequest 只能下载 bot 自己上传的图片，无法下载用户发送的图片。
    """
    from lark_oapi.api.im.v1 import GetMessageResourceRequest

    os.makedirs(RECEIVED_FILES_DIR, exist_ok=True)

    request = GetMessageResourceRequest.builder() \
        .message_id(message_id) \
        .file_key(image_key) \
        .type("image") \
        .build()
    response = lark_client.im.v1.message_resource.get(request)

    if not response.success():
        print(f"  ❌ 图片下载失败: {response.code} - {response.msg}")
        return None

    # 保存文件
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    filename = f"image_{timestamp}.png"
    filepath = os.path.join(RECEIVED_FILES_DIR, filename)

    with open(filepath, "wb") as f:
        f.write(response.file.read())

    file_size = os.path.getsize(filepath)
    print(f"  ✅ 图片已下载: {filepath} ({file_size} bytes)")
    return filepath


def download_feishu_file(message_id, file_key, file_name=None):
    """从飞书下载文件，返回本地保存路径"""
    from lark_oapi.api.im.v1 import GetMessageResourceRequest

    os.makedirs(RECEIVED_FILES_DIR, exist_ok=True)

    request = GetMessageResourceRequest.builder() \
        .message_id(message_id) \
        .file_key(file_key) \
        .type("file") \
        .build()
    response = lark_client.im.v1.message_resource.get(request)

    if not response.success():
        print(f"  ❌ 文件下载失败: {response.code} - {response.msg}")
        return None

    # 保存文件（带时间戳避免覆盖）
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    if file_name:
        name, ext = os.path.splitext(file_name)
        filename = f"{name}_{timestamp}{ext}"
    else:
        filename = f"file_{timestamp}"
    filepath = os.path.join(RECEIVED_FILES_DIR, filename)

    with open(filepath, "wb") as f:
        f.write(response.file.read())

    file_size = os.path.getsize(filepath)
    print(f"  ✅ 文件已下载: {filepath} ({file_size} bytes)")
    return filepath


# ===================== 命令处理器 =====================
# CDP 控制器（全局）
cdp = CdpController()
async_loop = None


async def handle_command(chat_id, cmd, args_text):
    """处理命令（对应 Remoat 的 bot.command）"""
    global cdp

    if cmd in ["help", "帮助"]:
        send_feishu_message(chat_id,
            "📋 命令列表（支持中英文）：\n\n"
            "💬 聊天\n"
            "/new | /新建 - 新建聊天\n\n"
            "⏹️ 控制\n"
            "/stop | /停止 - 停止生成\n"
            "/screenshot | /截图 - 截图\n\n"
            "⚙️ 设置\n"
            "/mode | /模式 - 查看/切换执行模式\n"
            "/model | /模型 - 切换 AI 模型\n\n"
            "📖 分析\n"
            "/progress | /进度 - ⚡实时查看任务进度（无需等待）\n"
            "/explain | /解释 - 解释当前对话步骤\n\n"
            "🔧 系统\n"
            "/status | /状态 - ⚡查看状态\n"
            "/reconnect | /重连 - 重连 CDP\n"
            "/ping | /测试 - ⚡检测连通\n"
            "/kill | /关闭 - ⚡强制关闭 Antigravity\n"
            "/restart | /重启 - ⚡强制重启 Antigravity（卡死恢复）\n"
            "/help | /帮助 - 显示帮助\n\n"
            "⚡标记的命令可在 AI 工作时并行执行，无需等待。\n"
            "直接发文本消息即可与 Antigravity 交互。"
        )
        return

    if cmd in ["status", "状态"]:
        connected = "🟢 已连接" if cdp.is_connected() else "🔴 未连接"
        extra_info = ""
        if cdp.is_connected():
            try:
                info = await cdp.get_chat_title()
                if info:
                    extra_info += f"\n📝 当前聊天: {info.get('title', '无')}"
            except Exception:
                pass
            try:
                mode = await cdp.get_current_mode()
                if mode:
                    mode_names = {"fast": "⚡ Fast", "plan": "📋 Plan"}
                    extra_info += f"\n🎯 当前模式: {mode_names.get(mode, mode)}"
            except Exception:
                pass
        send_feishu_message(chat_id, f"📊 状态\nCDP: {connected}{extra_info}")
        return

    if cmd in ["new", "新建"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接，请先 /reconnect")
            return
        result = await cdp.start_new_chat()
        if result.get("ok"):
            msg = result.get("message", "新聊天已创建")
            send_feishu_message(chat_id, f"💬 {msg}，发送消息开始对话。")
        else:
            send_feishu_message(chat_id, f"❌ 新建失败: {result.get('error')}")
        return

    if cmd in ["screenshot", "截图"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接")
            return
        send_feishu_message(chat_id, "📸 正在截图...")
        try:
            img_data = await cdp.take_screenshot()
            if img_data:
                send_feishu_image(chat_id, img_data)
            else:
                send_feishu_message(chat_id, "⚠️ 截图失败")
        except Exception as e:
            send_feishu_message(chat_id, f"⚠️ 截图异常: {str(e)[:200]}")
        return

    if cmd in ["stop", "停止"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接")
            return
        # 按 Escape 停止生成
        try:
            await cdp._call("Input.dispatchKeyEvent", {
                "type": "keyDown", "key": "Escape", "code": "Escape",
                "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27
            })
            await cdp._call("Input.dispatchKeyEvent", {
                "type": "keyUp", "key": "Escape", "code": "Escape",
                "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27
            })
            send_feishu_message(chat_id, "⏹️ 已发送停止信号")
        except Exception as e:
            send_feishu_message(chat_id, f"⚠️ 停止失败: {str(e)[:200]}")
        return

    if cmd in ["reconnect", "重连"]:
        send_feishu_message(chat_id, "🔄 正在重连 CDP...")
        cdp = CdpController()
        if await cdp.connect():
            send_feishu_message(chat_id, "✅ CDP 重连成功")
        else:
            send_feishu_message(chat_id, "❌ CDP 重连失败")
        return

    if cmd in ["ping", "测试"]:
        import socket
        hostname = socket.gethostname()
        send_feishu_message(chat_id, f"🏓 Pong! (来自主机: {hostname})")
        return

    # =================== /kill 命令（关闭 Antigravity） ===================
    if cmd in ["kill", "关闭"]:
        global _restarting
        _restarting = True  # 暂停看门狗
        send_feishu_message(chat_id, "🔪 正在关闭 Antigravity...")
        try:
            # 1. 先尝试优雅关闭（通过 CDP 发送 Browser.close，让 Antigravity 保存数据）
            graceful_closed = False
            if cdp.is_connected():
                try:
                    print("  🤝 尝试优雅关闭（Browser.close）...")
                    await cdp._call("Browser.close", {})
                    graceful_closed = True
                    print(f"  ⏳ 等待 {ANTIGRAVITY_GRACEFUL_WAIT}s 让数据持久化...")
                    await asyncio.sleep(ANTIGRAVITY_GRACEFUL_WAIT)
                except Exception as e:
                    print(f"  ⚠️ 优雅关闭失败: {e}，将使用强制关闭")

            # 2. 断开 CDP 连接
            try:
                old_ws = cdp.ws
                cdp.ws = None
                cdp.ws_url = None
                cdp.contexts = []
                if old_ws:
                    try:
                        await old_ws.close()
                    except Exception:
                        pass
            except Exception:
                pass

            # 3. 如果优雅关闭后仍有残留进程，强制杀掉
            check_result = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe"],
                capture_output=True, text=True, timeout=10
            )
            if "Antigravity.exe" in check_result.stdout:
                print("  🔪 仍有残留进程，强制关闭...")
                result = subprocess.run(
                    ["taskkill", "/IM", "Antigravity.exe", "/F"],
                    capture_output=True, text=True, timeout=15
                )
                killed_output = result.stdout.strip() or result.stderr.strip()
                close_method = "优雅关闭 + 强制清理" if graceful_closed else "强制关闭"
                send_feishu_message(chat_id, f"✅ Antigravity 已关闭（{close_method}）\n{killed_output}")
            else:
                send_feishu_message(chat_id, "✅ Antigravity 已优雅关闭（数据已保存）")
        except Exception as e:
            send_feishu_message(chat_id, f"❌ 关闭失败: {str(e)[:200]}")
        finally:
            _restarting = False
        return

    # =================== /restart 命令（重启 Antigravity） ===================
    if cmd in ["restart", "重启"]:
        _restarting = True  # 暂停看门狗，防止竞争
        send_feishu_message(chat_id, "🔄 正在重启 Antigravity...\n步骤: 优雅关闭 → 等待数据保存 → 启动 → 重连 CDP")
        try:
            # 1. 尝试优雅关闭（让 Antigravity 保存对话数据）
            if cdp.is_connected():
                try:
                    print("  🤝 尝试优雅关闭（Browser.close）...")
                    await cdp._call("Browser.close", {})
                    print(f"  ⏳ 等待 {ANTIGRAVITY_GRACEFUL_WAIT}s 让数据持久化...")
                    await asyncio.sleep(ANTIGRAVITY_GRACEFUL_WAIT)
                except Exception as e:
                    print(f"  ⚠️ 优雅关闭失败: {e}")

            # 2. 断开 CDP 连接
            try:
                old_ws = cdp.ws
                cdp.ws = None
                cdp.ws_url = None
                cdp.contexts = []
                if old_ws:
                    try:
                        await old_ws.close()
                    except Exception:
                        pass
            except Exception:
                pass
            print("  🔌 CDP 连接已断开")

            # 3. 确认进程已退出，未退出则强杀
            await asyncio.sleep(3)  # 再等一会确保优雅关闭完成
            check_result = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe"],
                capture_output=True, text=True, timeout=10
            )
            if "Antigravity.exe" in check_result.stdout:
                print("  🔪 优雅关闭后仍有残留进程，强制关闭...")
                kill_result = subprocess.run(
                    ["taskkill", "/IM", "Antigravity.exe", "/F", "/T"],
                    capture_output=True, text=True, timeout=15
                )
                kill_output = kill_result.stdout.strip() or kill_result.stderr.strip()
                print(f"  📋 taskkill 输出: {kill_output}")
                await asyncio.sleep(3)
            else:
                print("  ✅ Antigravity 已优雅退出")

            # 4. 再次确认进程完全退出
            check_result2 = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe"],
                capture_output=True, text=True, timeout=10
            )
            if "Antigravity.exe" in check_result2.stdout:
                print("  ⚠️ 仍有残留进程，最后一次强杀...")
                subprocess.run(
                    ["taskkill", "/IM", "Antigravity.exe", "/F", "/T"],
                    capture_output=True, text=True, timeout=10
                )
                await asyncio.sleep(3)

            # 5. 启动 Antigravity（带工作区路径）
            exe_path = ANTIGRAVITY_EXE_PATH
            if not os.path.exists(exe_path):
                send_feishu_message(chat_id, f"❌ Antigravity 可执行文件不存在: {exe_path}")
                _restarting = False
                return

            # 构建启动命令：exe + CDP 参数 + 工作区路径
            startup_cmd = [exe_path] + ANTIGRAVITY_ARGS
            if ANTIGRAVITY_WORKSPACE and os.path.isdir(ANTIGRAVITY_WORKSPACE):
                startup_cmd.append(ANTIGRAVITY_WORKSPACE)
                print(f"  🚀 启动 Antigravity: {exe_path} {' '.join(ANTIGRAVITY_ARGS)} {ANTIGRAVITY_WORKSPACE}")
            else:
                print(f"  🚀 启动 Antigravity: {exe_path} {' '.join(ANTIGRAVITY_ARGS)}")

            # 注意：不设置 STARTF_USESHOWWINDOW，否则窗口会被隐藏
            subprocess.Popen(
                startup_cmd,
                cwd=os.path.dirname(exe_path)
            )
            send_feishu_message(chat_id, f"🚀 Antigravity 已启动，等待 {ANTIGRAVITY_RESTART_WAIT}s 让 CDP 恢复...")

            # 6. 等待 CDP 端口可用并重连
            await asyncio.sleep(ANTIGRAVITY_RESTART_WAIT)
            cdp_new = CdpController()
            reconnect_ok = False
            for attempt in range(3):
                if await cdp_new.connect():
                    cdp = cdp_new
                    reconnect_ok = True
                    break
                print(f"  ⏳ CDP 重连第 {attempt + 1} 次失败，5 秒后重试...")
                await asyncio.sleep(5)

            if reconnect_ok:
                send_feishu_message(chat_id, "✅ Antigravity 重启完成！CDP 已重连。")
            else:
                send_feishu_message(chat_id, "⚠️ Antigravity 已启动，但 CDP 重连失败。\n请稍后尝试 /reconnect")

        except Exception as e:
            print(f"  ❌ restart 异常: {traceback.format_exc()}")
            send_feishu_message(chat_id, f"❌ 重启失败: {str(e)[:300]}")
        finally:
            _restarting = False  # 恢复看门狗
        return

    # =================== /mode 命令 ===================
    if cmd in ["mode", "模式"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接")
            return
        if args_text:
            # 切换模式: /mode fast 或 /mode plan
            mode_arg = args_text.strip().lower()
            if mode_arg not in ["fast", "plan"]:
                send_feishu_message(chat_id, f"⚠️ 无效模式: {mode_arg}\n可用: fast, plan")
                return
            try:
                result = await cdp.set_ui_mode(mode_arg)
                if result and result.get("ok"):
                    already = " (已经是该模式)" if result.get("alreadySelected") else ""
                    send_feishu_message(chat_id, f"✅ 已切换到 {result.get('mode', mode_arg)} 模式{already}")
                else:
                    send_feishu_message(chat_id, f"❌ 切换失败: {result.get('error', '未知错误') if result else '无响应'}")
            except Exception as e:
                send_feishu_message(chat_id, f"⚠️ 切换异常: {str(e)[:200]}")
        else:
            # 查看当前模式
            try:
                mode = await cdp.get_current_mode()
                mode_names = {"fast": "⚡ Fast", "plan": "📋 Plan"}
                if mode:
                    send_feishu_message(chat_id, f"🎯 当前模式: {mode_names.get(mode, mode)}\n\n切换: /mode fast 或 /mode plan")
                else:
                    send_feishu_message(chat_id, "⚠️ 无法检测当前模式\n\n尝试: /mode fast 或 /mode plan")
            except Exception as e:
                send_feishu_message(chat_id, f"⚠️ 获取模式失败: {str(e)[:200]}")
        return

    # =================== /model 命令 ===================
    if cmd in ["model", "模型"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接")
            return
        if args_text:
            # 切换模型: /model Claude 3.5 Sonnet
            model_name = args_text.strip()
            try:
                result = await cdp.set_ui_model(model_name)
                if result and result.get("ok"):
                    already = " (已经选中)" if result.get("alreadySelected") else ""
                    send_feishu_message(chat_id, f"✅ 已切换到 {result.get('model', model_name)}{already}")
                else:
                    send_feishu_message(chat_id, f"❌ 切换失败: {result.get('error', '未知错误') if result else '无响应'}")
            except Exception as e:
                send_feishu_message(chat_id, f"⚠️ 切换异常: {str(e)[:200]}")
        else:
            # 查看当前模型
            try:
                model = await cdp.get_current_model()
                if model:
                    send_feishu_message(chat_id, f"🤖 当前模型: {model}\n\n切换: /model <模型名称>")
                else:
                    send_feishu_message(chat_id, "⚠️ 无法检测当前模型，请先在 Antigravity 中打开模型下拉菜单\n\n切换: /model <模型名称>")
            except Exception as e:
                send_feishu_message(chat_id, f"⚠️ 获取模型失败: {str(e)[:200]}")
        return

    # =================== /explain 命令 ===================
    if cmd in ["explain", "解释"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接")
            return
        send_feishu_message(chat_id, "📝 正在提取对话上下文并分析...")
        try:
            # 提取对话上下文
            result = await cdp._eval(EXTRACT_CONVERSATION_SCRIPT)
            if not result or not isinstance(result, dict) or not result.get("messages"):
                send_feishu_message(chat_id, "⚠️ 未能提取到对话内容")
                return
            
            msgs = result["messages"]
            print(f"  📋 提取到 {len(msgs)} 条消息")
            
            # 拼接对话文本
            conversation_text = ""
            for msg in msgs:
                role = msg.get("role", "unknown")
                text = msg.get("text", "")
                role_label = {"user": "用户", "assistant": "AI", "human": "用户"}.get(role, role)
                conversation_text += f"\n---\n[{role_label}]:\n{text}\n"
            
            # 截取最后 6000 字（避免超过 API 限制）
            if len(conversation_text) > 6000:
                conversation_text = "...(前面内容已截断)..." + conversation_text[-6000:]
            
            print(f"  🚀 调用 Poe API ({EXPLAIN_MODEL})...")
            
            # 调用 Poe API
            explanation = call_poe_api(conversation_text, args_text.strip() if args_text else None)
            
            if explanation:
                # 通过 send_file.py 发送（可能内容较长）
                with open(REPLY_TMP_FILE, "w", encoding="utf-8") as f:
                    f.write(f"# 📝 对话步骤解释\n\n{explanation}")
                subprocess.run(
                    [sys.executable, SEND_FILE_SCRIPT, REPLY_TMP_FILE, "--text"],
                    capture_output=True, encoding="utf-8", errors="replace"
                )
                print(f"  ✅ 解释已发送 ({len(explanation)} 字)")
            else:
                send_feishu_message(chat_id, "⚠️ 未能生成解释")
        except Exception as e:
            print(f"  ❌ explain 异常: {traceback.format_exc()}")
            send_feishu_message(chat_id, f"❌ 解释失败: {str(e)[:200]}")
        return

    # =================== /progress 命令（可绕过队列并行执行） ===================
    if cmd in ["progress", "进度"]:
        if not cdp.is_connected():
            send_feishu_message(chat_id, "❌ CDP 未连接")
            return
        send_feishu_message(chat_id, "📊 正在分析任务进度...")
        try:
            # 1. 检查 AI 当前状态
            poll_result = await cdp._eval(COMBINED_POLL_SCRIPT)
            is_generating = False
            if poll_result and isinstance(poll_result, dict):
                is_generating = poll_result.get("isGenerating", False)

            # 2. 提取对话上下文
            conv_result = await cdp._eval(EXTRACT_CONVERSATION_SCRIPT)
            conversation_text = ""
            if conv_result and isinstance(conv_result, dict) and conv_result.get("messages"):
                for msg in conv_result["messages"]:
                    role = msg.get("role", "unknown")
                    text = msg.get("text", "")
                    role_label = {"user": "用户", "assistant": "AI", "human": "用户"}.get(role, role)
                    conversation_text += f"\n[{role_label}]: {text}\n"

            if not conversation_text.strip():
                send_feishu_message(chat_id, "⚠️ 未能提取到对话内容")
                return

            # 记录完整上下文信息（截取前保存）
            full_context_len = len(conversation_text)
            msg_count = len(conv_result["messages"]) if conv_result and isinstance(conv_result, dict) and conv_result.get("messages") else 0

            # 截取最后部分（仅用于 Poe API 分析）
            if len(conversation_text) > 5000:
                conversation_text = "...(前文省略)..." + conversation_text[-5000:]

            status_emoji = "🟡 AI 正在执行中" if is_generating else "🟢 AI 已完成/空闲"

            # 3. 调用 Poe API 分析进度
            progress_system = """你是一个任务进度分析助手。用户会给你 AI 编程助手的当前对话内容和执行状态。

请你从对话中提取 AI 的执行计划和步骤，生成结构化的进度报告：

格式要求：
📋 **任务**：一句话说明 AI 正在做什么

📍 **步骤进度**：（从对话中提取 AI 提到的步骤计划）
✅ 第1步：xxx（已完成）
✅ 第2步：xxx（已完成）
🔄 第3步：xxx（进行中）
⬜ 第4步：xxx（待执行）
⬜ 第5步：xxx（待执行）

📊 **进度**：3/5 步 | ████░░░░ 60%
⏳ **当前状态**：正在做什么 / 遇到什么问题 / 在等什么
📝 **已产出**：列出 AI 已经生成的文件或结果（如果有）

规则：
- 仔细阅读对话，AI 通常会在开头说明计划或在过程中提到"先做X，再做Y"
- 如果 AI 没有明确说步骤，就根据实际操作推断步骤
- 步骤数量根据实际情况而定，不要强行凑数
- 进度条用 █ 和 ░ 表示，直观显示完成比例
- 如果 AI 已完成，用 ✅ 标注所有步骤，并总结最终结果
- 简洁但信息量要足，适合手机阅读"""

            progress_user = f"当前状态: {status_emoji}\n\n以下是对话内容：\n{conversation_text}"

            print(f"  🚀 调用 Poe API 分析进度...")
            explanation = call_poe_api(
                conversation_text,
                system_prompt=progress_system,
                user_prompt=progress_user
            )

            if explanation:
                # 上下文长度信息
                ctx_kb = full_context_len / 1024
                if ctx_kb >= 1024:
                    ctx_display = f"{ctx_kb/1024:.1f} MB"
                else:
                    ctx_display = f"{ctx_kb:.1f} KB"
                context_info = f"📐 **上下文**：{full_context_len:,} 字 ({ctx_display}) | {msg_count} 轮对话\n\n"
                header = f"{status_emoji}\n{context_info}"
                # 使用独立的临时文件，避免覆盖 REPLY_TMP_FILE 导致主任务结果丢失
                progress_tmp = os.path.join(os.path.dirname(REPLY_TMP_FILE), "feishu_progress_tmp.md")
                with open(progress_tmp, "w", encoding="utf-8") as f:
                    f.write(header + explanation)
                subprocess.run(
                    [sys.executable, SEND_FILE_SCRIPT, progress_tmp, "--text"],
                    capture_output=True, encoding="utf-8", errors="replace"
                )
                print(f"  ✅ 进度分析已发送 ({len(explanation)} 字)")
            else:
                send_feishu_message(chat_id, f"{status_emoji}\n\n⚠️ 无法生成进度分析")

        except Exception as e:
            print(f"  ❌ progress 异常: {traceback.format_exc()}")
            send_feishu_message(chat_id, f"⚠️ 进度查询失败: {str(e)[:200]}")
        return

    if cmd in ["schedule", "定时", "任务"]:
        await handle_schedule_command(chat_id, args_text)
        return

    send_feishu_message(chat_id, f"⚠️ 未知命令: /{cmd}\n使用 /help 查看可用命令")


async def handle_file_message(chat_id, task):
    """处理文件/图片消息：下载到本地 → 注入 Antigravity 对话"""
    global cdp
    msg_type = task.get("msg_type")

    # 下载文件
    filepath = None
    if msg_type == "image":
        send_feishu_message(chat_id, "📥 正在下载图片...")
        filepath = download_feishu_image(task["message_id"], task["image_key"])
    elif msg_type == "file":
        file_name = task.get("file_name", "未知文件")
        send_feishu_message(chat_id, f"📥 正在下载文件: {file_name}...")
        filepath = download_feishu_file(task["message_id"], task["file_key"], file_name)
    else:
        send_feishu_message(chat_id, f"⚠️ 不支持的消息类型: {msg_type}")
        return

    if not filepath:
        send_feishu_message(chat_id, "❌ 文件下载失败")
        return

    send_feishu_message(chat_id, f"✅ 已下载到本地: {os.path.basename(filepath)}")

    # 确保 CDP 连接
    if not cdp.is_connected():
        cdp_new = CdpController()
        if not await cdp_new.connect():
            send_feishu_message(chat_id, f"📁 文件已保存到: {filepath}\n（CDP 未连接，无法自动注入 Antigravity）")
            return
        cdp = cdp_new

    # 构建注入文本：告知 AI 收到了文件
    file_type_name = "图片" if msg_type == "image" else "文件"
    accompanying_text = task.get("accompanying_text", "")
    if accompanying_text:
        inject_text = f"[📱飞书远程] 用户通过飞书发送了一个{file_type_name}并附言: {accompanying_text}\n文件已下载到: {filepath}{FEISHU_REPLY_TEMPLATE}"
    else:
        inject_text = f"[📱飞书远程] 用户通过飞书发送了一个{file_type_name}，已下载到本地: {filepath}\n请确认已收到。{FEISHU_REPLY_TEMPLATE}"

    # 注入消息到 Antigravity
    result = await cdp.inject_message(inject_text)
    if not result.get("ok"):
        send_feishu_message(chat_id, f"📁 文件已保存到: {filepath}\n（注入 Antigravity 失败: {result.get('error')}）")
        return

    # 等待 AI 完成
    await cdp.wait_for_completion()
    await asyncio.sleep(3)

    # 检查 AI 是否已回复
    reply_sent = _check_reply_sent()
    if reply_sent:
        print(f"  ✅ 文件消息处理完成：AI 已通过 send_file.py 发送回复")
    else:
        print(f"  ⚠️ 文件消息处理：未检测到 AI 回复，尝试 DOM 回退")
        await _handle_dom_fallback(chat_id)


async def handle_batch_file_message(chat_id, task):
    """批量处理多张图片：下载所有图片 → 合并成一条消息注入 Antigravity"""
    global cdp
    items = task.get("items", [])
    count = len(items)

    send_feishu_message(chat_id, f"📥 正在批量下载 {count} 张图片...")

    # 1. 下载所有图片
    downloaded_paths = []
    for i, item in enumerate(items, 1):
        try:
            filepath = download_feishu_image(item["message_id"], item["image_key"])
            if filepath:
                downloaded_paths.append(filepath)
                print(f"  📷 [{i}/{count}] 下载成功: {os.path.basename(filepath)}")
            else:
                print(f"  ⚠️ [{i}/{count}] 下载失败")
        except Exception as e:
            print(f"  ❌ [{i}/{count}] 下载异常: {e}")

    if not downloaded_paths:
        send_feishu_message(chat_id, "❌ 所有图片下载失败")
        return

    send_feishu_message(chat_id, f"✅ 已下载 {len(downloaded_paths)}/{count} 张图片，正在发送给 AI...")

    # 2. 确保 CDP 连接
    if not cdp.is_connected():
        cdp_new = CdpController()
        if not await cdp_new.connect():
            paths_text = "\n".join(f"  - {p}" for p in downloaded_paths)
            send_feishu_message(chat_id, f"📁 图片已保存到:\n{paths_text}\n（CDP 未连接，无法自动注入 Antigravity）")
            return
        cdp = cdp_new

    # 3. 合并成一条消息注入 Antigravity
    paths_list = "\n".join(f"  {i+1}. {p}" for i, p in enumerate(downloaded_paths))
    inject_text = (
        f"[📱飞书远程] 用户通过飞书一次性发送了 {len(downloaded_paths)} 张图片，"
        f"已全部下载到本地:\n{paths_list}\n"
        f"请查看所有图片后统一回复。"
        f"{FEISHU_REPLY_TEMPLATE}"
    )

    # 注入消息到 Antigravity
    result = await cdp.inject_message(inject_text)
    if not result.get("ok"):
        paths_text = "\n".join(f"  - {p}" for p in downloaded_paths)
        send_feishu_message(chat_id, f"📁 图片已保存到:\n{paths_text}\n（注入 Antigravity 失败: {result.get('error')}）")
        return

    # 4. 等待 AI 完成
    await cdp.wait_for_completion()
    await asyncio.sleep(3)

    # 检查 AI 是否已回复
    reply_sent = _check_reply_sent()
    if reply_sent:
        print(f"  ✅ 批量图片处理完成：AI 已通过 send_file.py 发送回复")
    else:
        print(f"  ⚠️ 批量图片处理：未检测到 AI 回复，尝试 DOM 回退")
        await _handle_dom_fallback(chat_id)


async def handle_text_message(chat_id, text, open_id):
    """处理普通文本消息（注入到 Antigravity）
    
    两种模式：
    1. 模板模式（USE_TEMPLATE_MODE=True）：消息加上 [📱飞书远程] 前缀和回复模板，
       AI 完成后自己调用 send_file.py 发送结果到飞书。本函数只等待完成。
    2. DOM 模式（旧模式）：轮询 DOM 提取回复文本，由本函数发送到飞书。
    """
    global cdp

    print(f"\n📩 处理消息: \"{text[:50]}{'...' if len(text) > 50 else ''}\"")
    send_feishu_message(chat_id, f"⏳ 正在处理...")

    # 确保 CDP 连接
    if not cdp.is_connected():
        print("  🔌 重新连接 CDP...")
        cdp = CdpController()
        if not await cdp.connect():
            send_feishu_message(chat_id, "❌ 无法连接 Antigravity CDP。")
            return

    # 主动健康检查
    try:
        health = await cdp._eval("1+1")
        if health is None:
            print("  ⚠️ CDP 健康检查失败，尝试重连...")
            cdp = CdpController()
            if not await cdp.connect():
                send_feishu_message(chat_id, "❌ CDP 重连失败，无法处理消息。")
                return
            print("  ✅ CDP 重连成功")
    except Exception as e:
        print(f"  ⚠️ CDP 健康检查异常: {e}，尝试重连...")
        cdp = CdpController()
        if not await cdp.connect():
            send_feishu_message(chat_id, "❌ CDP 重连失败，无法处理消息。")
            return
        print("  ✅ CDP 重连成功")

    try:
        if USE_TEMPLATE_MODE:
            # ========== 模板模式：AI 主动发送到飞书 ==========
            await _handle_template_mode(chat_id, text)
        else:
            # ========== DOM 模式（旧模式）：轮询提取回复 ==========
            await _handle_dom_mode(chat_id, text)
    except Exception as e:
        print(f"  ❌ 处理异常: {traceback.format_exc()}")
        send_feishu_message(chat_id, f"❌ 处理出错: {str(e)[:300]}")


async def _handle_template_mode(chat_id, text):
    """模板模式：添加飞书远程标记 → AI 自己通过 send_file.py 回传结果"""
    global cdp

    # 清理旧的回复临时文件
    if os.path.exists(REPLY_TMP_FILE):
        try:
            os.remove(REPLY_TMP_FILE)
        except Exception:
            pass

    # 构建带模板的消息
    template_text = f"[📱飞书远程] {text}{FEISHU_REPLY_TEMPLATE}"
    print(f"  📝 模板模式：注入 {len(template_text)} 字（原文 {len(text)} 字 + 模板）")

    # 注入消息
    result = await cdp.inject_message(template_text)
    if not result.get("ok"):
        send_feishu_message(chat_id, f"❌ 注入失败: {result.get('error')}")
        return

    # 等待 AI 完成（不提取 DOM 内容）
    completed = await cdp.wait_for_completion()

    # 等待额外时间，让 send_file.py 有机会执行完
    await asyncio.sleep(3)

    # 检查 AI 是否已成功发送（回复临时文件是否存在且被使用）
    reply_sent = _check_reply_sent()
    if reply_sent:
        print(f"  ✅ 模板模式成功：AI 已通过 send_file.py 发送回复")
        # 不需要额外操作，AI 已直接发送到飞书
    else:
        print(f"  ⚠️ 模板模式：未检测到 AI 回复发送，尝试 DOM 回退")
        # 回退到 DOM 提取
        await _handle_dom_fallback(chat_id)


def _check_reply_sent():
    """检查 AI 是否已通过 send_file.py 发送了回复
    
    判断依据：回复临时文件存在且最近 60 秒内被修改过
    """
    if not os.path.exists(REPLY_TMP_FILE):
        return False
    try:
        mtime = os.path.getmtime(REPLY_TMP_FILE)
        age = time.time() - mtime
        if age < 60:  # 文件在 60 秒内被修改过
            return True
    except Exception:
        pass
    return False


async def _handle_dom_fallback(chat_id):
    """DOM 回退：从页面提取回复内容（用于模板模式失败时的兜底）"""
    global cdp
    print(f"  🔄 DOM 回退提取...")
    try:
        result = await cdp._eval(COMBINED_POLL_SCRIPT)
        if result and isinstance(result, dict):
            raw_text = result.get("responseText") or ""
            if raw_text:
                cleaned = strip_thinking_content(raw_text)
                if cleaned.strip():
                    # 取最后 2000 字作为最可能的新回复
                    if len(cleaned) > MAX_MSG_LENGTH:
                        cleaned = "...\n" + cleaned[-MAX_MSG_LENGTH:]
                    send_feishu_message(chat_id, f"📋 (DOM回退) {cleaned}")
                    print(f"  📤 DOM 回退发送 {len(cleaned)} 字")
                    return
    except Exception as e:
        print(f"  ⚠️ DOM 回退失败: {e}")
    
    send_feishu_message(chat_id, "⚠️ 任务可能已完成，但未能获取回复。请用 /screenshot 查看。")


async def _handle_dom_mode(chat_id, text):
    """DOM 模式（旧模式）：轮询 DOM 提取回复并发送到飞书"""
    global cdp

    # 注入前捕获 baseline
    baseline = await cdp.capture_baseline()
    print(f"  📋 Baseline: {len(baseline)} 字")

    # 注入消息
    result = await cdp.inject_message(text)
    if not result.get("ok"):
        send_feishu_message(chat_id, f"❌ 注入失败: {result.get('error')}")
        return

    # 增量推送回调
    pushed_total = 0

    def on_progress(full_stripped_text, already_sent_len):
        nonlocal pushed_total
        new_part = full_stripped_text[already_sent_len:]
        if new_part.strip():
            cleaned = strip_thinking_content(new_part)
            if cleaned.strip():
                send_feishu_message(chat_id, cleaned)
                pushed_total = len(full_stripped_text)
                print(f"  📤 增量推送 +{len(cleaned)} 字 (累计 {pushed_total} 字)")
            else:
                print(f"  🚫 增量推送被过滤（thinking 内容, {len(new_part)} 字）")

    # 轮询等待回复
    response = await cdp.poll_response(
        baseline_content=baseline,
        on_progress=on_progress
    )

    if response:
        stripped = CdpController._strip_baseline(response, baseline)
        if stripped:
            response = stripped
        response = strip_thinking_content(response)
        if not response.strip():
            print(f"  🚫 回复内容全部为 thinking，不发送")
            send_feishu_message(chat_id, "⚠️ 本轮回复为 AI 思考过程，无正式回复内容。")
            return

        remaining = response[pushed_total:] if len(response) > pushed_total else ""
        if remaining.strip():
            cleaned_remaining = strip_thinking_content(remaining)
            if cleaned_remaining.strip():
                send_feishu_message(chat_id, cleaned_remaining)
                print(f"  📤 最终补发 {len(cleaned_remaining)} 字")
        elif pushed_total == 0:
            send_feishu_message(chat_id, response)
    else:
        send_feishu_message(chat_id, "⚠️ 未获取到回复，请用 /screenshot 查看。")


# ===================== 消息队列（串行处理，杜绝 WebSocket 并发） =====================
# 用 asyncio.Queue 替代 threading.Lock + 多线程：
# - handle_feishu_message（同步回调）将任务入队
# - _message_worker（异步协程）从队列串行消费
# - 所有 CDP 操作在同一个协程中执行，彻底杜绝并发 recv
_message_queue = None  # asyncio.Queue，在事件循环启动后初始化
_is_processing = False
_last_chat_id = None   # 记录最近一次收到消息的 chat_id，供定时任务使用

# ===================== 图片消息防抖缓冲 =====================
# 用户从飞书一次发多张图片时，飞书API会拆成多条消息逐条推送
# 防抖机制：收到图片后等待 IMAGE_DEBOUNCE_SECONDS 秒，期间若有新图片则重置计时
# 计时结束后将所有缓冲图片打包成一个 batch_file_message 入队
IMAGE_DEBOUNCE_SECONDS = 5  # 防抖等待时间（秒）
_image_buffer = []           # 缓冲的图片任务列表
_image_buffer_lock = threading.Lock()  # 线程安全锁
_image_debounce_timer = None  # 防抖定时器


def _enqueue_task(task_dict):
    """线程安全地将任务放入异步队列"""
    if _message_queue is None or async_loop is None:
        print("  ❌ 消息队列或事件循环未初始化")
        return
    async_loop.call_soon_threadsafe(_message_queue.put_nowait, task_dict)


def _buffer_image(task_dict):
    """将图片任务放入防抖缓冲区，等待批量处理"""
    global _image_debounce_timer
    with _image_buffer_lock:
        _image_buffer.append(task_dict)
        count = len(_image_buffer)
        print(f"  📷 图片已缓冲（当前 {count} 张），等待 {IMAGE_DEBOUNCE_SECONDS}s 防抖...")
        # 重置防抖定时器
        if _image_debounce_timer is not None:
            _image_debounce_timer.cancel()
        _image_debounce_timer = threading.Timer(IMAGE_DEBOUNCE_SECONDS, _flush_image_buffer)
        _image_debounce_timer.daemon = True
        _image_debounce_timer.start()


def _flush_image_buffer():
    """防抖计时器到期：将缓冲的图片打包入队"""
    global _image_debounce_timer
    with _image_buffer_lock:
        if not _image_buffer:
            return
        buffered = list(_image_buffer)
        _image_buffer.clear()
        _image_debounce_timer = None

    count = len(buffered)
    if count == 1:
        # 只有1张图，按原有逻辑单独处理
        print(f"  📷 防抖结束：1张图片，单独处理")
        _enqueue_task(buffered[0])
    else:
        # 多张图，打包成批量任务
        print(f"  📷 防抖结束：{count}张图片，批量打包处理")
        chat_id = buffered[0].get("chat_id")
        open_id = buffered[0].get("open_id")
        _enqueue_task({
            "type": "batch_file_message",
            "chat_id": chat_id,
            "open_id": open_id,
            "items": buffered,
        })


async def _message_worker():
    """消息消费者协程：串行处理所有飞书消息，确保同一时间只有一个 CDP 操作"""
    global _is_processing
    print("  🔄 消息队列消费者已启动")
    while True:
        task = await _message_queue.get()
        _is_processing = True
        print(f"  📋 worker 取到任务: type={task.get('type')}, text={str(task.get('text',''))[:30]}")
        try:
            task_type = task.get("type")
            chat_id = task.get("chat_id")
            if task_type == "command":
                print(f"  🔧 执行命令: /{task['cmd']}")
                await handle_command(chat_id, task["cmd"], task["args_text"])
            elif task_type == "batch_file_message":
                items = task.get("items", [])
                print(f"  📷 批量处理 {len(items)} 张图片")
                await handle_batch_file_message(chat_id, task)
            elif task_type == "file_message":
                print(f"  📁 处理文件消息: {task.get('msg_type')}")
                await handle_file_message(chat_id, task)
            elif task_type == "message":
                print(f"  💬 处理消息: {task['text'][:30]}")
                await handle_text_message(chat_id, task["text"], task["open_id"])
        except Exception as e:
            print(f"  ❌ 任务处理异常: {e}")
            traceback.print_exc()
        finally:
            _is_processing = False
            _message_queue.task_done()


def handle_feishu_message(data: lark.im.v1.P2ImMessageReceiveV1) -> None:
    """飞书消息事件回调（同步，只负责入队）"""
    global _last_chat_id, _feishu_ws_last_event_time, _feishu_ws_dead_since
    # 更新飞书 WS 活跃时间戳（证明主线程仍在正常接收消息）
    _feishu_ws_last_event_time = time.time()
    _feishu_ws_dead_since = 0.0  # 收到消息说明 WS 恢复了，清除死亡标记
    event = data.event
    msg = event.message
    sender = event.sender

    try:
        content = json.loads(msg.content)
    except Exception:
        content = {}

    open_id = sender.sender_id.open_id
    chat_id = msg.chat_id
    _last_chat_id = chat_id  # 记录最近的 chat_id，供定时任务使用
    msg_type = msg.message_type

    print(f"\n{'='*50}")
    print(f"📨 收到飞书消息 | 类型: {msg_type} | 发送者: {open_id}")
    print(f"   内容: {json.dumps(content, ensure_ascii=False)[:100]}")
    print(f"{'='*50}")

    # 历史遗留消息防倒灌机制：如果消息创建时间距今超过 120 秒，说明是掉线重连后飞书重传的滞留消息，直接丢弃
    try:
        if hasattr(msg, 'create_time') and msg.create_time:
            create_time_ms = int(msg.create_time)
            current_time_ms = int(time.time() * 1000)
            age_seconds = (current_time_ms - create_time_ms) / 1000.0
            if age_seconds > 120:
                print(f"  ⏭️ 丢弃历史滞留消息 (已过期 {age_seconds:.1f} 秒)")
                send_feishu_message(chat_id, f"🗑️ 发现并丢弃了一条你 {age_seconds:.1f} 秒前发送的历史滞留消息，避免队列堵塞！")
                return
    except Exception as e:
        print(f"  ⚠️ 处理消息时间戳异常: {e}")

    # 如果上一条消息还在处理中，通知用户排队
    if _is_processing:
        send_feishu_message(chat_id, "⏳ 上一条消息还在处理中，请稍等...")

    # 根据消息类型分发处理
    if msg_type == "text":
        text = content.get("text", "").strip()
        if not text:
            return
        # 判断是否为命令
        if text.startswith("/"):
            parts = text[1:].split(None, 1)
            cmd = parts[0].lower() if parts else ""
            args_text = parts[1] if len(parts) > 1 else ""

            # 队列清理命令：一键清空堆积任务
            if cmd in ["clear", "清理", "清空", "stop", "停止"]:
                if _message_queue is None:
                    return
                cleared_count = 0
                while not _message_queue.empty():
                    _message_queue.get_nowait()
                    _message_queue.task_done()
                    cleared_count += 1
                print(f"  🗑️ 已清空队列 {cleared_count} 个任务")
                send_feishu_message(chat_id, f"✅ 已成功清空堆积队列，移除了 {cleared_count} 个等待执行的任务！")
                return

            # 旁路命令：绕过串行队列，直接并行执行（只读操作）
            if cmd in BYPASS_COMMANDS:
                print(f"  ⚡ 旁路命令: /{cmd}（绕过队列直接执行）")
                asyncio.run_coroutine_threadsafe(
                    handle_command(chat_id, cmd, args_text),
                    async_loop
                )
            else:
                _enqueue_task({"type": "command", "chat_id": chat_id, "cmd": cmd, "args_text": args_text})
        else:
            _enqueue_task({"type": "message", "chat_id": chat_id, "text": text, "open_id": open_id})

    elif msg_type == "image":
        image_key = content.get("image_key", "")
        if image_key:
            # 使用防抖缓冲：多张图片会在5秒内合并后一起处理
            _buffer_image({
                "type": "file_message", "chat_id": chat_id, "open_id": open_id,
                "msg_type": "image", "message_id": msg.message_id, "image_key": image_key,
            })
        else:
            print(f"  ⚠️ 图片消息缺少 image_key")

    elif msg_type == "file":
        file_key = content.get("file_key", "")
        file_name = content.get("file_name", "")
        if file_key:
            _enqueue_task({
                "type": "file_message", "chat_id": chat_id, "open_id": open_id,
                "msg_type": "file", "message_id": msg.message_id,
                "file_key": file_key, "file_name": file_name,
            })
        else:
            print(f"  ⚠️ 文件消息缺少 file_key")

    else:
        print(f"  ⏭️ 跳过不支持的消息类型: {msg_type}")


# ===================== 定时任务调度器 =====================

# 任务执行历史文件：记录每个任务最后一次执行的日期，用于错过补发
SCHEDULER_HISTORY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scheduled_tasks_history.json")

# 智能避让：定时任务注入前检查用户是否在用 Antigravity
SCHEDULER_IDLE_CHECK_INTERVAL = 30   # 忙时重新检查间隔（秒）
SCHEDULER_MAX_WAIT_FOR_IDLE = 600    # 最多等待空闲时间（秒）

async def _is_antigravity_busy():
    """检查 Antigravity 是否正在被用户使用
    
    检查两个条件：
    1. _is_processing = True → 消息队列中有任务正在处理
    2. CDP 检测到 stop button → AI 正在生成回复
    """
    # 条件1：消息队列正在处理
    if _is_processing:
        return True
    
    # 条件2：CDP 检测 AI 是否正在生成
    if cdp.is_connected():
        try:
            result = await cdp._eval(COMBINED_POLL_SCRIPT)
            if result and isinstance(result, dict) and result.get("isGenerating", False):
                return True
        except Exception:
            pass  # CDP 查询失败不算忙
    
    return False

async def _wait_for_idle_and_new_chat(task_name):
    """等待 Antigravity 空闲，然后新建聊天
    
    返回 True = 成功（已空闲且新建了聊天），False = 超时放弃
    """
    start_time = time.time()
    was_busy = False
    
    while time.time() - start_time < SCHEDULER_MAX_WAIT_FOR_IDLE:
        busy = await _is_antigravity_busy()
        if not busy:
            if was_busy:
                print(f"  ✅ [{task_name}] 用户已空闲，准备注入")
                # 额外等几秒，确保用户操作完全结束
                await asyncio.sleep(5)
            
            # 新建聊天，避免打断用户之前的对话
            if cdp.is_connected():
                try:
                    result = await cdp.start_new_chat()
                    if result and result.get("ok"):
                        print(f"  ✅ [{task_name}] 已新建聊天")
                        await asyncio.sleep(1)
                    else:
                        print(f"  ℹ️ [{task_name}] 新建聊天: {result.get('message', '已是空聊天') if result else '未知'}")
                except Exception as e:
                    print(f"  ⚠️ [{task_name}] 新建聊天异常: {e}")
            
            return True
        
        if not was_busy:
            was_busy = True
            print(f"  ⏳ [{task_name}] 用户正在使用 Antigravity，等待空闲...")
            if _last_chat_id:
                send_feishu_message(_last_chat_id, f"⏳ 定时任务【{task_name}】等待中（你正在使用 Antigravity，空闲后自动执行）")
        
        await asyncio.sleep(SCHEDULER_IDLE_CHECK_INTERVAL)
    
    print(f"  ⚠️ [{task_name}] 等待空闲超时 ({SCHEDULER_MAX_WAIT_FOR_IDLE}s)，强制执行")
    return True  # 超时也执行，不能无限等

async def _safe_inject_scheduled_task(chat_id, task_name, task_message, task_key, is_catchup=False):
    """安全注入定时任务：等待空闲 → 新建聊天 → 注入消息
    
    Args:
        chat_id: 飞书 chat_id
        task_name: 任务名称
        task_message: 要注入的消息内容
        task_key: 任务唯一标识
        is_catchup: 是否为补发任务
    """
    # 等待空闲并新建聊天
    await _wait_for_idle_and_new_chat(task_name)
    
    # 通知飞书
    if is_catchup:
        send_feishu_message(chat_id, f"🔄 [补发] 定时任务: 【{task_name}】（服务当时不在线）")
    else:
        send_feishu_message(chat_id, f"⏰ 定时任务触发: 【{task_name}】")
    
    # 注入到消息队列
    _enqueue_task({
        "type": "message",
        "chat_id": chat_id,
        "text": task_message,
        "open_id": "scheduled_task_catchup" if is_catchup else "scheduled_task",
    })

def _load_scheduled_tasks():
    """从文件加载定时任务配置，不存在则使用默认配置"""
    if os.path.exists(SCHEDULED_TASKS_FILE):
        try:
            with open(SCHEDULED_TASKS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"  ⚠️ 加载定时任务配置失败: {e}")
    return list(DEFAULT_SCHEDULED_TASKS)

def _save_scheduled_tasks(tasks):
    """保存定时任务配置到文件"""
    try:
        with open(SCHEDULED_TASKS_FILE, 'w', encoding='utf-8') as f:
            json.dump(tasks, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  ⚠️ 保存定时任务配置失败: {e}")

def _load_scheduler_history():
    """加载任务执行历史（记录每个任务最后执行的日期）"""
    if os.path.exists(SCHEDULER_HISTORY_FILE):
        try:
            with open(SCHEDULER_HISTORY_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def _save_scheduler_history(history):
    """保存任务执行历史"""
    try:
        with open(SCHEDULER_HISTORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  ⚠️ 保存执行历史失败: {e}")

def _task_should_run_today(task, now):
    """检查某个任务是否应该在今天执行（通过星期/日期过滤）"""
    task_weekday = task.get("weekday")
    task_weekdays = task.get("weekdays")
    task_monthday = task.get("monthday")
    
    if task_weekday is not None and now.weekday() != task_weekday:
        return False
    if task_weekdays is not None and now.weekday() not in task_weekdays:
        return False
    if task_monthday is not None and now.day != task_monthday:
        return False
    return True

def _record_task_execution(task_key, date_str):
    """记录任务执行到历史日志"""
    history = _load_scheduler_history()
    history[task_key] = date_str
    _save_scheduler_history(history)

async def _check_missed_tasks():
    """启动时检查并补发错过的定时任务
    
    逻辑：遍历所有任务，如果某任务今天应执行且时间已过但未记录执行，则补发。
    补发时在飞书通知中标注 [补发]，让用户知道这不是实时触发的。
    """
    import datetime
    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    current_time = now.strftime("%H:%M")
    
    tasks = _load_scheduled_tasks()
    history = _load_scheduler_history()
    missed_tasks = []
    
    for task in tasks:
        if not task.get("enabled", True):
            continue
        task_time = task.get("time", "")
        task_name = task.get("name", task_time)
        task_key = f"{task_time}_{task_name}"
        
        # 检查今天是否应该执行这个任务
        if not _task_should_run_today(task, now):
            continue
        
        # 检查时间是否已过
        if task_time >= current_time:
            continue  # 时间还没到，等正常调度
        
        # 检查今天是否已执行过
        last_run = history.get(task_key, "")
        if last_run == today_str:
            continue  # 今天已执行
        
        # 这个任务被错过了
        missed_tasks.append(task)
    
    if not missed_tasks:
        print(f"  ✅ 无错过的定时任务")
        return
    
    print(f"\n{'='*50}")
    print(f"  🔄 检测到 {len(missed_tasks)} 个错过的定时任务，准备补发...")
    print(f"{'='*50}")
    
    # 等待 chat_id 可用（最多等 30 秒）
    wait_count = 0
    while not _last_chat_id and wait_count < 30:
        await asyncio.sleep(1)
        wait_count += 1
    
    if not _last_chat_id:
        print(f"  ⚠️ 无法补发：没有可用的 chat_id（尚未收到过飞书消息）")
        return
    
    for task in missed_tasks:
        task_time = task.get("time", "")
        task_name = task.get("name", task_time)
        task_message = task.get("message", "")
        task_key = f"{task_time}_{task_name}"
        
        print(f"  🔄 补发任务: [{task_name}] (原定 {task_time})")
        
        # 安全注入：等待空闲 → 新建聊天 → 注入
        await _safe_inject_scheduled_task(_last_chat_id, task_name, task_message, task_key, is_catchup=True)
        
        # 记录已执行
        _record_task_execution(task_key, now.strftime("%Y-%m-%d"))
        
        # 补发任务之间等一下，避免一次性塞太多
        await asyncio.sleep(5)
    
    print(f"  ✅ 已补发 {len(missed_tasks)} 个错过的任务")


def _check_feishu_ws_health():
    """检查飞书 WebSocket 主线程健康状态
    
    三层判定逻辑：
    1. SDK 的 _conn 对象存在 → 健康（即使空闲也可能只是没有消息）
    2. _conn 为 None + 空闲超过阈值 → 判定死亡，开始死亡计时
    3. 死亡计时超过 FEISHU_WS_FORCE_EXIT_AFTER → os._exit(1) 自杀，让看门狗重启
    
    Returns:
        True: 健康，可以写入心跳
        False: 不健康，停止写入心跳
    """
    global _feishu_ws_dead_since
    now = time.time()
    
    # 检查 SDK 连接对象
    ws_conn_alive = False
    if _feishu_ws_client is not None:
        try:
            ws_conn_alive = _feishu_ws_client._conn is not None
        except Exception:
            pass
    
    # 距离上次收到消息的时间
    idle_seconds = now - _feishu_ws_last_event_time if _feishu_ws_last_event_time > 0 else 0
    
    # 层级 1：SDK 连接存在 → 健康
    if ws_conn_alive:
        if _feishu_ws_dead_since > 0:
            print(f"  ✅ 飞书 WS 已恢复（SDK _conn 重新建立）")
            _feishu_ws_dead_since = 0.0
        return True
    
    # 层级 2：SDK 连接不存在但还在宽限期内
    if idle_seconds < FEISHU_WS_IDLE_THRESHOLD:
        # 可能是瞬时断连，SDK 正在自动重连中
        return True
    
    # 层级 2b：SDK 连接断了且超过空闲阈值 → 判定死亡
    if _feishu_ws_dead_since == 0.0:
        _feishu_ws_dead_since = now
        print(f"  💀 飞书 WS 被判定死亡（_conn=None, 空闲 {idle_seconds:.0f}s > {FEISHU_WS_IDLE_THRESHOLD}s）")
        print(f"     停止心跳，{FEISHU_WS_FORCE_EXIT_AFTER}s 内无恢复将 os._exit(1)")
    
    dead_duration = now - _feishu_ws_dead_since
    
    # 层级 3：死亡超时 → 自杀
    if dead_duration >= FEISHU_WS_FORCE_EXIT_AFTER:
        print(f"  ☠️ 飞书 WS 已死亡 {dead_duration:.0f}s，超过 {FEISHU_WS_FORCE_EXIT_AFTER}s 仍无恢复")
        print(f"     执行 os._exit(1) 强制退出，交给看门狗重启...")
        # 尝试通知用户（如果飞书 API 还能用的话）
        if _last_chat_id:
            try:
                send_feishu_message(_last_chat_id, f"☠️ 飞书 WS 连接已死亡 {dead_duration:.0f}s，即将自杀重启...")
            except Exception:
                pass
        time.sleep(1)
        os._exit(1)  # 强制退出，看门狗会重启
    
    # 死亡中但还没达到自杀时间
    print(f"  ⚠️ 飞书 WS 死亡中（已 {dead_duration:.0f}s / {FEISHU_WS_FORCE_EXIT_AFTER}s）")
    return False


async def _scheduler_worker():
    """定时任务调度器：每隔 SCHEDULER_CHECK_INTERVAL 秒检查一次，到时间就注入消息
    
    增强功能：
    - 持久化执行历史（scheduled_tasks_history.json）
    - 启动时自动检查并补发错过的任务
    """
    import datetime
    # 记录今天已触发的任务（按 task_key 去重），避免同一分钟内重复触发
    triggered_today = set()
    last_date = datetime.date.today()
    
    print("  ⏰ 定时任务调度器已启动（含错过补发机制）")
    
    # 等待系统完全初始化
    await asyncio.sleep(10)
    
    # 🔄 启动时检查错过的任务
    try:
        await _check_missed_tasks()
    except Exception as e:
        print(f"  ⚠️ 错过任务检查失败: {e}")
    
    # 从历史记录恢复今天已触发的任务（防止重复触发）
    history = _load_scheduler_history()
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    for key, last_run in history.items():
        if last_run == today_str:
            triggered_today.add(key)
    
    while True:
        try:
            now = datetime.datetime.now()
            today = now.date()
            
            # 跨天重置
            if today != last_date:
                triggered_today.clear()
                last_date = today
                print(f"  ⏰ 新的一天 ({today})，定时任务计数器已重置")
            
            current_time = now.strftime("%H:%M")
            tasks = _load_scheduled_tasks()
            
            for task in tasks:
                if not task.get("enabled", True):
                    continue
                task_time = task.get("time", "")
                task_message = task.get("message", "")
                task_name = task.get("name", task_time)
                task_key = f"{task_time}_{task_name}"
                
                # 检查今天是否应该执行
                if not _task_should_run_today(task, now):
                    continue
                
                if task_time == current_time and task_key not in triggered_today:
                    triggered_today.add(task_key)
                    
                    # 记录执行历史
                    _record_task_execution(task_key, today.strftime("%Y-%m-%d"))
                    
                    print(f"\n{'='*50}")
                    print(f"  ⏰ 定时任务触发: [{task_name}] @ {task_time}")
                    print(f"  📝 消息: {task_message[:50]}...")
                    print(f"{'='*50}")
                    
                    # 安全注入：等待空闲 → 新建聊天 → 注入
                    if _last_chat_id:
                        await _safe_inject_scheduled_task(_last_chat_id, task_name, task_message, task_key)
                    else:
                        print(f"  ⚠️ 定时任务无法执行：没有可用的 chat_id（尚未收到过任何飞书消息）")
            
        except Exception as e:
            print(f"  ⚠️ 调度器异常: {e}")
        
        # ============== 飞书 WS 健康感知心跳 ==============
        # 只有当飞书 WS 确认健康时才写入心跳；否则停止心跳让看门狗发现并重启
        ws_healthy = _check_feishu_ws_health()
        if ws_healthy:
            try:
                with open(HEARTBEAT_FILE, 'w') as hf:
                    hf.write(str(time.time()))
            except Exception:
                pass
        else:
            print(f"  ⚠️ 飞书 WS 不健康，停止写入心跳（等待看门狗重启）")
        # ==================================================

        await asyncio.sleep(SCHEDULER_CHECK_INTERVAL)


async def handle_schedule_command(chat_id, args_text):
    """处理 /schedule 命令：查看和管理定时任务
    
    用法：
      /schedule           - 查看所有定时任务
      /schedule add HH:MM 任务名称 消息内容  - 添加定时任务
      /schedule del 序号   - 删除定时任务
      /schedule on 序号    - 启用定时任务
      /schedule off 序号   - 禁用定时任务
    """
    tasks = _load_scheduled_tasks()
    args = args_text.strip()
    
    if not args or args in ("list", "查看"):
        # 列出所有定时任务
        if not tasks:
            send_feishu_message(chat_id, "📋 暂无定时任务")
            return
        lines = ["⏰ 定时任务列表：\n"]
        for i, t in enumerate(tasks, 1):
            status = "✅" if t.get("enabled", True) else "❌"
            name = t.get("name", "未命名")
            lines.append(f"{i}. {status} [{t['time']}] {name}")
            lines.append(f"   消息: {t['message'][:60]}{'...' if len(t['message']) > 60 else ''}")
        send_feishu_message(chat_id, "\n".join(lines))
    
    elif args.startswith(("add ", "添加 ")):
        # 添加定时任务：/schedule add 21:00 任务名 消息内容
        parts = args.split(None, 3)
        if len(parts) < 4:
            send_feishu_message(chat_id, "用法: /schedule add HH:MM 任务名称 消息内容")
            return
        _, stime, name, message = parts
        # 验证时间格式
        try:
            h, m = map(int, stime.split(":"))
            assert 0 <= h <= 23 and 0 <= m <= 59
            stime = f"{h:02d}:{m:02d}"
        except Exception:
            send_feishu_message(chat_id, "❌ 时间格式错误，请用 HH:MM（如 21:00）")
            return
        tasks.append({"time": stime, "message": message, "enabled": True, "name": name})
        _save_scheduled_tasks(tasks)
        send_feishu_message(chat_id, f"✅ 已添加定时任务：[{stime}] {name}")
    
    elif args.startswith(("del ", "删除 ")):
        try:
            idx = int(args.split()[1]) - 1
            if 0 <= idx < len(tasks):
                removed = tasks.pop(idx)
                _save_scheduled_tasks(tasks)
                send_feishu_message(chat_id, f"✅ 已删除: [{removed['time']}] {removed.get('name', '')}")
            else:
                send_feishu_message(chat_id, f"❌ 序号超出范围（1-{len(tasks)}）")
        except (ValueError, IndexError):
            send_feishu_message(chat_id, "用法: /schedule del 序号")
    
    elif args.startswith(("on ", "启用 ")):
        try:
            idx = int(args.split()[1]) - 1
            if 0 <= idx < len(tasks):
                tasks[idx]["enabled"] = True
                _save_scheduled_tasks(tasks)
                send_feishu_message(chat_id, f"✅ 已启用: [{tasks[idx]['time']}] {tasks[idx].get('name', '')}")
            else:
                send_feishu_message(chat_id, f"❌ 序号超出范围")
        except (ValueError, IndexError):
            send_feishu_message(chat_id, "用法: /schedule on 序号")
    
    elif args.startswith(("off ", "禁用 ")):
        try:
            idx = int(args.split()[1]) - 1
            if 0 <= idx < len(tasks):
                tasks[idx]["enabled"] = False
                _save_scheduled_tasks(tasks)
                send_feishu_message(chat_id, f"✅ 已禁用: [{tasks[idx]['time']}] {tasks[idx].get('name', '')}")
            else:
                send_feishu_message(chat_id, f"❌ 序号超出范围")
        except (ValueError, IndexError):
            send_feishu_message(chat_id, "用法: /schedule off 序号")
    
    else:
        send_feishu_message(chat_id, "用法:\n/schedule - 查看任务\n/schedule add HH:MM 名称 消息 - 添加\n/schedule del 序号 - 删除\n/schedule on/off 序号 - 启用/禁用")


async def _cdp_watchdog():
    """看门狗协程：每 60 秒检查 CDP 连接状态，断开则自动重连"""
    global cdp
    import socket
    _hostname = socket.gethostname()
    _start_time = time.time()  # 记录看门狗启动时间（≈进程启动时间）
    status_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "status.json")
    print("  🐕 CDP 看门狗已启动（每 60 秒检查一次）")
    await asyncio.sleep(30)  # 初始等待，让系统完成启动
    while True:
        try:
            # --- 导出当前状态到 JSON ---
            _now = time.time()
            status_data = {
                "timestamp": _now,
                "time_str": time.strftime("%Y-%m-%d %H:%M:%S"),
                "hostname": _hostname,
                "start_time": _start_time,
                "cdp_connected": cdp.is_connected() if cdp else False,
                "queue_size": _message_queue.qsize() if _message_queue else 0,
                "is_processing": _is_processing,
                "restarting": _restarting,
                "feishu_connected": (_feishu_ws_client._conn is not None) if _feishu_ws_client else False,
                "feishu_ws_healthy": _check_feishu_ws_health(),
                "feishu_ws_last_event_age": round(_now - _feishu_ws_last_event_time, 1) if _feishu_ws_last_event_time > 0 else -1,
                "feishu_ws_conn_alive": (_feishu_ws_client._conn is not None) if _feishu_ws_client else None,
                "feishu_ws_dead_since": round(_now - _feishu_ws_dead_since, 1) if _feishu_ws_dead_since > 0 else 0,
            }
            try:
                with open(status_file, "w", encoding="utf-8") as f:
                    json.dump(status_data, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
            # --------------------------
            # 如果正在重启中，跳过检查（防止与 restart 命令竞争 cdp 变量）
            if _restarting:
                print("  🐕 看门狗：检测到 _restarting 标志，跳过本轮检查")
                await asyncio.sleep(10)
                continue
            if not cdp.is_connected():
                print(f"\n{'='*50}")
                print(f"  🐕 看门狗检测到 CDP 断开，尝试自动重连...")
                print(f"{'='*50}")
                
                # 检查 Antigravity 是否在运行，未运行则自动拉起
                try:
                    check_result = subprocess.run(
                        ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe"],
                        capture_output=True, text=True, timeout=10
                    )
                    if "Antigravity.exe" not in check_result.stdout:
                        print("  ⚠️ Antigravity 未运行，看门狗正在自动拉起...")
                        if _last_chat_id:
                            try:
                                send_feishu_message(_last_chat_id, "🐕 Antigravity 进程不存在，看门狗正在自动后台拉起...")
                            except Exception:
                                pass
                        
                        exe_path = ANTIGRAVITY_EXE_PATH
                        if os.path.exists(exe_path):
                            startup_cmd = [exe_path] + ANTIGRAVITY_ARGS
                            if ANTIGRAVITY_WORKSPACE and os.path.isdir(ANTIGRAVITY_WORKSPACE):
                                startup_cmd.append(ANTIGRAVITY_WORKSPACE)
                            
                            subprocess.Popen(
                                startup_cmd,
                                cwd=os.path.dirname(exe_path)
                            )
                            print(f"  🚀 看门狗已隐式启动 Antigravity，等待 {ANTIGRAVITY_RESTART_WAIT}s 让 CDP 恢复...")
                            await asyncio.sleep(ANTIGRAVITY_RESTART_WAIT)
                        else:
                            print(f"  ❌ Antigravity 可执行文件不存在: {exe_path}")
                except Exception as e:
                    print(f"  ⚠️ 拉起 Antigravity 失败: {e}")

                cdp = CdpController()
                if await cdp.connect():
                    print(f"  ✅ 看门狗：CDP 自动重连成功")
                    # 如果有最近的 chat_id，通知用户
                    if _last_chat_id:
                        try:
                            send_feishu_message(_last_chat_id, "🐕 CDP 连接断开后已自动重连成功")
                        except Exception:
                            pass
                else:
                    print(f"  ⚠️ 看门狗：CDP 重连失败，60 秒后再试")
        except Exception as e:
            print(f"  ⚠️ 看门狗异常: {e}")
        await asyncio.sleep(60)


def run_async_loop():
    """在子线程中运行异步事件循环"""
    global async_loop, _message_queue
    async_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(async_loop)
    # 在事件循环线程中初始化队列和消费者
    _message_queue = asyncio.Queue()
    async_loop.create_task(_message_worker())
    # 启动定时任务调度器
    async_loop.create_task(_scheduler_worker())
    # 启动 CDP 看门狗（自动检测断连并重连）
    async_loop.create_task(_cdp_watchdog())
    async_loop.run_forever()


def main():
    print("=" * 60)
    print("  🦞 飞书远程控制 Antigravity")
    print("  基于 Remoat CDP + 飞书 WebSocket")
    print("=" * 60)

    # 启动异步事件循环线程（包含消息队列消费者）
    async_thread = threading.Thread(target=run_async_loop, daemon=True)
    async_thread.start()
    time.sleep(0.5)

    # 初始连接 CDP
    print("\n🔌 初始化 CDP 连接...")
    try:
        future = asyncio.run_coroutine_threadsafe(cdp.connect(), async_loop)
        future.result(timeout=30)
    except Exception as e:
        print(f"  ⚠️ CDP 初始连接失败（可通过 /reconnect 重连）: {e}")

    # 创建飞书事件处理器
    event_handler = lark.EventDispatcherHandler.builder("", "") \
        .register_p2_im_message_receive_v1(handle_feishu_message) \
        .build()

    global _feishu_ws_client, _feishu_ws_last_event_time
    ws_client = lark.ws.Client(
        APP_ID, APP_SECRET,
        event_handler=event_handler,
        log_level=lark.LogLevel.INFO
    )
    _feishu_ws_client = ws_client  # 暴露给子线程做健康检查
    _feishu_ws_last_event_time = time.time()  # 初始化为启动时间（给一个宽限期）

    print("\n🚀 飞书远程控制已启动！")
    print("   命令: /new /status /screenshot /stop /reconnect /help /ping")
    print("   直接发消息 = 与 Antigravity 对话")
    print("   按 Ctrl+C 退出\n")

    ws_client.start()


if __name__ == "__main__":
    # 外层无限重启循环：任何异常（如 WebSocket 断连）都不会导致进程退出
    MAX_RESTART_INTERVAL = 10  # 重启间隔（秒）
    restart_count = 0
    while True:
        try:
            restart_count += 1
            if restart_count > 1:
                print(f"\n{'='*60}")
                print(f"  🔄 第 {restart_count} 次启动（自动重启）")
                print(f"{'='*60}")
            main()
            # 如果 main() 正常返回（不应该），也重启
            print(f"\n⚠️ main() 正常退出，{MAX_RESTART_INTERVAL} 秒后重启...")
        except KeyboardInterrupt:
            print("\n👋 手动退出，再见！")
            break
        except Exception as e:
            print(f"\n❌ 进程异常退出: {e}")
            print(f"   {MAX_RESTART_INTERVAL} 秒后自动重启...")
        time.sleep(MAX_RESTART_INTERVAL)
