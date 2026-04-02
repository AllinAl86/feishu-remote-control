# -*- coding: utf-8 -*-
"""
Antigravity 自动同意脚本（独立 CDP 版）
复用飞书远程控制的 CDP 连接方案 + compositor.js 的按钮检测逻辑
作为独立 Python 进程运行，不依赖任何 VS Code 扩展

用法：python auto_accept_cdp.py
"""
import json
import time
import http.client
import asyncio
import sys
import signal
import os

try:
    import websockets
except ImportError:
    print("❌ 需要安装 websockets: pip install websockets")
    sys.exit(1)

# ===================== 配置 =====================
CDP_PORTS = [9000, 9222, 9223, 9333, 9444, 9555, 9666]
POLL_INTERVAL = 2.0          # 轮询间隔（秒）
RECONNECT_INTERVAL = 5.0     # 重连间隔（秒）
MAX_RECONNECT_WAIT = 30.0    # 最大重连等待（秒）
STATUS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_accept_status.json")
STATUS_WRITE_INTERVAL = 10   # 状态文件写入间隔（秒）

# 按钮文本模式（综合三个插件：hasugoii + pesosz + yazanbaker）
# 按优先级排序：优先级越高的放前面
CLICK_PATTERNS = [
    'run',                    # 运行终端命令（最高优先级）
    'accept',                 # 接受代码更改
    'accept all',             # 接受所有更改
    'always allow',           # 始终允许
    'allow this conversation',# 本次对话允许
    'allow',                  # 允许（单次）
    'allow once',             # 允许一次
    'keep waiting',           # 保持等待（agent 思考中）
    'retry',                  # 重试（错误恢复）
    'continue',               # 继续生成
    'proceed',                # 继续执行
    'trust',                  # 信任工作区
    'confirm',                # 确认操作
    'save all',               # 保存所有文件
    'yes',                    # 是/确认
]

# 展开/输入相关按钮（需要特殊上下文检查）
EXPAND_PATTERNS = [
    'requires input',         # "N steps requires input" 展开提示
    'expand',                 # 展开折叠内容
]

# 拒绝/阻止模式（安全保护，这些按钮永远不会被点击）
REJECT_PATTERNS = [
    'skip', 'reject', 'cancel', 'close', 'refine', 'deny',
    'no', 'dismiss', 'abort', 'ask every time',
    'don\'t allow', 'do not allow', 'block', 'disable',
]

# Antigravity VS Code 命令 ID（从 pesosz 提取）
# 这些命令可通过 CDP 的 Runtime.evaluate 调用 vscode API 执行
SAFE_COMMAND_IDS = [
    'antigravity.command.accept',
    'antigravity.agent.acceptAgentStep',
    'antigravity.interactiveCascade.acceptSuggestedAction',
    'antigravity.terminalCommand.accept',
    'antigravity.terminalCommand.run',
    'antigravity.executeCascadeAction',
    'antigravity.command.continue',
    'antigravity.agent.continue',
    'antigravity.command.continueGenerating',
    'antigravity.continueGenerating',
    'antigravity.command.alwaysAllow',
    'antigravity.agent.alwaysAllow',
    'antigravity.permission.alwaysAllow',
    'antigravity.browser.alwaysAllow',
    'antigravity.command.allowOnce',
    'antigravity.permission.allowOnce',
    'antigravity.agent.allowOnce',
]
# ================================================

# 注入到 Antigravity 页面的 JS 脚本
# 融合三个插件精华：
# - hasugoii: 基础轮询 + "Always Run" 下拉菜单处理
# - pesosz: VS Code 命令执行 + 安全命令过滤
# - yazanbaker: MutationObserver 零轮询 + 重试熔断器 + data-testid 匹配
AUTO_ACCEPT_SCRIPT = r"""(() => {
    const CLICK_PATTERNS = """ + json.dumps(CLICK_PATTERNS) + r""";
    const EXPAND_PATTERNS = """ + json.dumps(EXPAND_PATTERNS) + r""";
    const REJECT_PATTERNS = """ + json.dumps(REJECT_PATTERNS) + r""";
    
    // === Diff/merge 编辑器标签（避免误点 diff 区域的 accept 按钮）===
    const DIFF_LABELS = ['accept changes', 'accept incoming', 'accept current',
                         'accept both', 'use theirs', 'use ours', 'use mine'];

    // === 获取按钮自身文本（排除子 checkbox/label）===
    function getButtonOwnText(el) {
        let ownText = '';
        for (let i = 0; i < el.childNodes.length; i++) {
            const node = el.childNodes[i];
            if (node.nodeType === 3) {
                ownText += node.textContent;
            } else if (node.nodeType === 1) {
                const tag = (node.tagName || '').toLowerCase();
                if (tag === 'input' || tag === 'label' || tag === 'checkbox') continue;
                const childText = (node.textContent || '').trim();
                if (childText.length <= 30) {
                    ownText += ' ' + childText;
                }
            }
        }
        ownText = ownText.trim();
        if (!ownText) ownText = (el.textContent || '').trim();
        return ownText.toLowerCase();
    }

    // === 检查是否在 diff 编辑器内 ===
    function isInDiffEditor(el) {
        const text = getButtonOwnText(el);
        for (const label of DIFF_LABELS) {
            if (text.indexOf(label) !== -1) return true;
        }
        let parent = el;
        for (let d = 0; d < 5 && parent; d++) {
            const cls = (parent.className || '').toLowerCase();
            if (cls.indexOf('monaco-diff-editor') !== -1 || cls.indexOf('merge-editor') !== -1) return true;
            parent = parent.parentElement;
        }
        return false;
    }

    // === 检查是否在下拉菜单/弹窗/命令面板内 ===
    function isInsideDropdownOrMenu(el) {
        let node = el.parentElement;
        let depth = 0;
        while (node && depth < 15) {
            const cls = (node.className || '').toString().toLowerCase();
            const role = (node.getAttribute && node.getAttribute('role') || '').toLowerCase();
            if (cls.indexOf('suggest') !== -1 || cls.indexOf('autocomplete') !== -1 ||
                cls.indexOf('dropdown') !== -1 || cls.indexOf('quick-input') !== -1 ||
                cls.indexOf('popup') !== -1 || cls.indexOf('context-menu') !== -1 ||
                cls.indexOf('command-palette') !== -1 || cls.indexOf('parameter-hints') !== -1) {
                return true;
            }
            if (role === 'listbox' || role === 'menu' || role === 'dialog') return true;
            node = node.parentElement;
            depth++;
        }
        return false;
    }

    // === 检查自动补全建议框是否可见（避免与 slash 命令冲突）===
    function isSuggestionWidgetVisible() {
        try {
            const suggestWidgets = document.querySelectorAll('.suggest-widget, .editor-widget.suggest-widget');
            for (const w of suggestWidgets) {
                if (w.style.display !== 'none' && w.getBoundingClientRect().height > 0) return true;
            }
        } catch(e) {}
        return false;
    }

    // === 检查元素是否可见 ===
    function isVisible(el) {
        if (!el || !el.isConnected) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && rect.width > 0 && rect.height > 0
            && style.visibility !== 'hidden'
            && style.pointerEvents !== 'none' && !el.disabled
            && el.getAttribute('aria-disabled') !== 'true';
    }

    // === 词边界检查（yazanbaker：防止文件名误匹配如 "accept-test.js"）===
    const _wordBoundaryRegex = /[a-z0-9_\-\.]/i;
    function isWordBoundary(str, keyLen) {
        if (str.length === keyLen) return true;
        const nextChar = str.charAt(keyLen);
        // 允许键盘快捷键后缀：如 "AcceptAlt+⏎"
        if (/^(alt|ctrl|shift|cmd|meta|⌘|⌥|⇧|⌃)/.test(str.substring(keyLen))) return true;
        return !_wordBoundaryRegex.test(nextChar);
    }

    // === 上溯找最近的可点击元素（yazanbaker）===
    function closestClickable(node) {
        let el = node;
        while (el && el !== document.body) {
            const tag = (el.tagName || '').toLowerCase();
            if (tag === 'button' || tag === 'a' || tag.includes('button') || tag.includes('btn') ||
                el.getAttribute('role') === 'button' || el.getAttribute('role') === 'link' ||
                el.classList.contains('cursor-pointer') ||
                el.onclick || el.getAttribute('tabindex') === '0') {
                return el;
            }
            // Antigravity 特有选择器
            if ((el.className || '').toString().toLowerCase().indexOf('bg-ide-button-background') !== -1) {
                return el;
            }
            el = el.parentElement;
        }
        return node;
    }

    // === 遍历所有文档（含 iframe + Shadow DOM）===
    function getDocuments(root) {
        root = root || document;
        let docs = [root];
        try {
            const iframes = root.querySelectorAll('iframe, frame');
            for (const iframe of iframes) {
                try {
                    const d = iframe.contentDocument || (iframe.contentWindow && iframe.contentWindow.document);
                    if (d) docs = docs.concat(getDocuments(d));
                } catch(e) {}
            }
        } catch(e) {}
        return docs;
    }

    function queryAll(selector) {
        const results = [];
        for (const doc of getDocuments()) {
            try {
                const els = doc.querySelectorAll(selector);
                for (const el of els) results.push(el);
            } catch(e) {}
        }
        // Shadow DOM
        try {
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
            let node;
            while ((node = walker.nextNode())) {
                if (node.shadowRoot) {
                    try {
                        const shadowEls = node.shadowRoot.querySelectorAll(selector);
                        for (const el of shadowEls) {
                            if (!results.includes(el)) results.push(el);
                        }
                    } catch(e) {}
                }
            }
        } catch(e) {}
        return results;
    }

    // === 单次遍历按钮扫描器（yazanbaker：O(D) 复杂度）===
    function findButtons(root, texts) {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
        let wNode;
        const results = [];

        while ((wNode = walker.nextNode())) {
            // 递归进入 Shadow DOM
            if (wNode.shadowRoot) {
                const shadowResults = findButtons(wNode.shadowRoot, texts);
                results.push(...shadowResults);
            }

            // data-testid / data-action 快捷匹配（yazanbaker）
            const testId = (wNode.getAttribute('data-testid') || wNode.getAttribute('data-action') || '').toLowerCase();
            if (testId.includes('alwaysallow') || testId.includes('always-allow') || testId.includes('allow') ||
                testId.includes('accept') || testId.includes('run')) {
                const tag1 = (wNode.tagName || '').toLowerCase();
                if (tag1 === 'button' || tag1.includes('button') || wNode.getAttribute('role') === 'button') {
                    if (isVisible(wNode) && !isInDiffEditor(wNode)) {
                        results.push({ node: wNode, text: testId, source: 'data-attr' });
                        continue;
                    }
                }
            }

            const nodeText = (wNode.textContent || '').trim().toLowerCase();
            if (nodeText.length > 50 || nodeText.length === 0) continue;

            // 检查拒绝模式
            let isRejected = false;
            for (const rp of REJECT_PATTERNS) {
                if (nodeText === rp || nodeText.indexOf(rp) === 0) { isRejected = true; break; }
            }
            if (isRejected) continue;

            // 检查点击模式
            for (let t = 0; t < texts.length; t++) {
                const text = texts[t];
                let isMatch = false;

                // 精确匹配或前缀匹配
                if (nodeText === text) {
                    isMatch = true;
                } else if (text.length >= 3 && nodeText.startsWith(text) && isWordBoundary(nodeText, text.length)) {
                    isMatch = true;
                } else if (nodeText.startsWith(text + ' ') && nodeText.length <= text.length * 5) {
                    isMatch = true;
                }

                if (!isMatch) continue;

                // 上溯找可点击元素
                const clickable = closestClickable(wNode);
                const tag2 = (clickable.tagName || '').toLowerCase();
                const isButton = tag2 === 'button' || tag2 === 'a' || tag2.includes('button') ||
                    clickable.getAttribute('role') === 'button' ||
                    clickable.classList.contains('cursor-pointer') ||
                    (clickable.className || '').toString().toLowerCase().indexOf('bg-ide-button-background') !== -1 ||
                    clickable.onclick || clickable.getAttribute('tabindex') === '0';

                if (!isButton) continue;
                if (!isVisible(clickable)) continue;
                if (clickable.disabled || clickable.getAttribute('aria-disabled') === 'true') continue;
                if (isInDiffEditor(clickable)) continue;

                results.push({ node: clickable, text: text, source: 'text-match' });
                break;
            }
        }
        return results;
    }

    // === "Always Run/Allow" 下拉菜单处理（hasugoii）===
    function clickAlwaysRunDropdown() {
        if (isSuggestionWidgetVisible()) return [];
        // 只查找实际的菜单项角色，不包含 li（太宽泛会误匹配聊天内容）
        const dropdownSelectors = ['[role="menuitem"]', '[role="option"]', '.dropdown-item', '.menu-item'];
        const clicked = [];
        for (const sel of dropdownSelectors) {
            const items = queryAll(sel);
            for (const item of items) {
                const text = (item.textContent || '').trim().toLowerCase();
                // 严格限制：只匹配短文本（菜单项通常不超过30字符）
                if (text.length > 30) continue;
                if (text === 'always run' || text === 'always allow' ||
                    (text.indexOf('always') !== -1 && (text.indexOf('run') !== -1 || text.indexOf('allow') !== -1))) {
                    if (isVisible(item)) {
                        item.dispatchEvent(new MouseEvent('click', { view: window, bubbles: true, cancelable: true }));
                        clicked.push('dropdown: ' + text);
                    }
                }
            }
        }
        return clicked;
    }

    // === "Requires Input" / "Expand" 处理 ===
    // 功能保留但静默：不显示在日志和看板中（Python 层已过滤）
    // 永久标记 data-aa-done：同一元素整个会话只点一次
    function clickExpandButtons() {
        const clicked = [];
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
        let wNode;
        while ((wNode = walker.nextNode())) {
            const nodeText = (wNode.textContent || '').trim().toLowerCase();
            if (nodeText.length > 80 || nodeText.length < 3) continue;

            // "requires input" 提示
            if (nodeText.indexOf('requires input') !== -1 && nodeText.length <= 40) {
                const clickable = closestClickable(wNode);
                if (clickable.getAttribute('data-aa-done')) continue;
                if (isVisible(clickable) && !clickable.disabled) {
                    if (clickable.getAttribute('aria-expanded') !== 'true' &&
                        clickable.getAttribute('data-state') !== 'open' &&
                        clickable.getAttribute('data-state') !== 'expanded') {
                        clickable.setAttribute('data-aa-done', '1');
                        clickable.click();
                        clicked.push('requires input');
                    }
                }
            }
            // "expand" 按钮（仅限父级含 requires input 上下文）
            if (nodeText.replace(/[^a-z]/g, '') === 'expand') {
                let hasContext = false;
                let p = wNode;
                for (let up = 0; up < 6 && p && p !== document.body; up++) {
                    p = p.parentElement;
                    if (p && (p.textContent || '').toLowerCase().indexOf('requires input') !== -1) {
                        hasContext = true; break;
                    }
                }
                if (hasContext) {
                    const clickable = closestClickable(wNode);
                    if (clickable.getAttribute('data-aa-done')) continue;
                    if (isVisible(clickable) && !clickable.disabled &&
                        clickable.getAttribute('aria-expanded') !== 'true') {
                        clickable.setAttribute('data-aa-done', '1');
                        clickable.click();
                        clicked.push('expand');
                    }
                }
            }
        }
        return clicked;
    }

    // === 重试熔断器（yazanbaker：防止无限重试循环）===
    if (!window.__AA_RECOVERY_TS) window.__AA_RECOVERY_TS = [];
    function checkCircuitBreaker(matchedText) {
        const isRecovery = matchedText === 'retry' || matchedText === 'continue';
        if (!isRecovery) {
            window.__AA_RECOVERY_TS = [];
            return false;
        }
        const now = Date.now();
        window.__AA_RECOVERY_TS = window.__AA_RECOVERY_TS.filter(ts => now - ts < 60000);
        if (window.__AA_RECOVERY_TS.length >= 3) return true;
        window.__AA_RECOVERY_TS.push(now);
        return false;
    }

    // === 主逻辑：分类扫描并点击 ===
    const result = { actions: [], expands: [], dropdowns: [] };

    // 1. 普通按钮（run/accept/allow 等 — 真正的同意操作）
    try {
        const buttons = findButtons(document.body, [...CLICK_PATTERNS]);
        for (const btn of buttons) {
            if (checkCircuitBreaker(btn.text)) continue;
            btn.node.dispatchEvent(new MouseEvent('click', { view: window, bubbles: true, cancelable: true }));
            result.actions.push(btn.text);
        }
    } catch(e) {}

    // 2. "Always Run" 下拉菜单
    try {
        const d = clickAlwaysRunDropdown();
        result.dropdowns.push(...d);
    } catch(e) {}

    // 3. Expand 按钮（辅助操作，不计入主要点击数）
    try {
        const e = clickExpandButtons();
        result.expands.push(...e);
    } catch(e) {}

    return result;
})()"""


# ===================== CDP 连接（复用飞书方案） =====================

def _ws_is_open(ws):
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


class CdpAutoAccept:
    """通过 CDP 实现自动同意"""

    def __init__(self):
        self.ws = None
        self.ws_url = None
        self.msg_id = 0
        self._pending = {}
        self._reader_task = None
        self._running = True
        self.stats = {"action_clicks": 0, "expand_clicks": 0, "dropdown_clicks": 0, "cycles": 0, "errors": 0, "reconnects": 0}
        self.click_history = []  # 最近点击记录 [{time, text, type}]
        self.start_time = time.time()
        self._last_status_write = 0

    def discover_target(self):
        """发现 Antigravity CDP 目标（与飞书方案一致）"""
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
                        print(f"  ✅ 找到 CDP 目标: {target.get('title', 'unknown')} (port {port})")
                        return True
            except Exception:
                continue
        print("  ❌ 未找到 CDP 目标（Antigravity 是否以 --remote-debugging-port 启动？）")
        return False

    async def connect(self):
        """连接 CDP"""
        if not self.ws_url:
            if not self.discover_target():
                return False
        try:
            self.ws = await websockets.connect(
                self.ws_url, max_size=10*1024*1024, ping_interval=30, ping_timeout=10
            )
            self._pending = {}
            self._reader_task = asyncio.ensure_future(self._ws_reader())
            await asyncio.sleep(0.2)
            print("  ✅ CDP 连接成功")
            return True
        except Exception as e:
            print(f"  ❌ CDP 连接失败: {e}")
            self.ws = None
            return False

    async def disconnect(self):
        """断开 CDP"""
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None

    async def reconnect(self):
        """重连 CDP（带退避重试）"""
        await self.disconnect()
        self.ws_url = None
        wait = RECONNECT_INTERVAL
        while self._running:
            self.stats["reconnects"] += 1
            print(f"\n🔄 重连 CDP（第 {self.stats['reconnects']} 次，等待 {wait:.0f}s）...")
            await asyncio.sleep(wait)
            if not self._running:
                break
            if self.discover_target() and await self.connect():
                return True
            wait = min(wait * 1.5, MAX_RECONNECT_WAIT)
        return False

    async def _ws_reader(self):
        """后台 WebSocket 消息读取"""
        try:
            async for raw in self.ws:
                data = json.loads(raw)
                msg_id = data.get("id")
                if msg_id is not None and msg_id in self._pending:
                    self._pending[msg_id].set_result(data)
        except Exception as e:
            if self._running:
                print(f"  ⚠️ WebSocket reader 断开: {e}")

    async def _call(self, method, params=None):
        """发送 CDP 命令"""
        if not _ws_is_open(self.ws):
            raise ConnectionError("CDP 未连接")
        self.msg_id += 1
        mid = self.msg_id
        future = asyncio.get_event_loop().create_future()
        self._pending[mid] = future
        try:
            await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            data = await asyncio.wait_for(future, timeout=10)
            if data.get("error"):
                raise Exception(data["error"].get("message", str(data["error"])))
            return data.get("result")
        except asyncio.TimeoutError:
            raise
        finally:
            self._pending.pop(mid, None)

    async def _eval(self, expression):
        """执行 JS 并返回值"""
        result = await self._call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True
        })
        if not result:
            return None
        ex = result.get("exceptionDetails")
        if ex:
            return None
        inner = result.get("result", {})
        if inner.get("type") == "undefined":
            return None
        return inner.get("value")

    async def poll_and_click(self):
        """单次轮询：注入脚本检测并点击按钮"""
        try:
            result = await self._eval(AUTO_ACCEPT_SCRIPT)
            if not result or not isinstance(result, dict):
                return 0
            total = 0
            # 处理 action 类点击（真正的同意操作）
            for btn_text in result.get("actions", []):
                self.stats["action_clicks"] += 1
                self.click_history.append({"time": time.strftime("%H:%M:%S"), "text": btn_text, "type": "action"})
                print(f"  ✅ 同意: \"{btn_text}\" (总计 {self.stats['action_clicks']})")
                total += 1
            # 处理 dropdown 类点击
            for btn_text in result.get("dropdowns", []):
                self.stats["dropdown_clicks"] += 1
                self.click_history.append({"time": time.strftime("%H:%M:%S"), "text": btn_text, "type": "dropdown"})
                print(f"  📋 下拉: \"{btn_text}\"")
                total += 1
            # 处理 expand 类点击（静默记录，不打印）
            for btn_text in result.get("expands", []):
                self.stats["expand_clicks"] += 1
                self.click_history.append({"time": time.strftime("%H:%M:%S"), "text": btn_text, "type": "expand"})
                total += 1
            # 只保留最近 50 条
            if len(self.click_history) > 50:
                self.click_history = self.click_history[-50:]
            return total
        except ConnectionError:
            raise
        except Exception as e:
            self.stats["errors"] += 1
            if "disconnected" in str(e).lower() or "close" in str(e).lower():
                raise ConnectionError(str(e))
            return 0

    async def run(self):
        """主循环"""
        print("=" * 50)
        print("🤖 Antigravity 自动同意脚本（独立 CDP 版）")
        print(f"   轮询间隔: {POLL_INTERVAL}s")
        print(f"   点击模式: {', '.join(CLICK_PATTERNS[:5])}...")
        print(f"   CDP 端口: {CDP_PORTS}")
        print("   按 Ctrl+C 停止")
        print("=" * 50)

        # 首次连接
        while self._running:
            if self.discover_target() and await self.connect():
                break
            print(f"  ⏳ {RECONNECT_INTERVAL}s 后重试...")
            await asyncio.sleep(RECONNECT_INTERVAL)

        # 主轮询循环
        consecutive_errors = 0
        last_status_time = time.time()
        while self._running:
            self.stats["cycles"] += 1
            try:
                clicked = await self.poll_and_click()
                consecutive_errors = 0

                # 每 60 秒打印一次状态
                if time.time() - last_status_time > 60:
                    print(f"  📊 状态: {self.stats['cycles']} 轮询 | {self.stats['action_clicks']} 同意 | {self.stats['expand_clicks']} 展开 | {self.stats['errors']} 错误")
                    last_status_time = time.time()

                # 定期写状态文件
                self._write_status()

            except (ConnectionError, websockets.exceptions.ConnectionClosed) as e:
                consecutive_errors += 1
                print(f"  ⚠️ 连接断开: {e}")
                if not await self.reconnect():
                    if not self._running:
                        break
                    print("  ❌ 重连失败，继续重试...")
                    continue
                consecutive_errors = 0

            except Exception as e:
                consecutive_errors += 1
                self.stats["errors"] += 1
                if consecutive_errors >= 10:
                    print(f"  ⚠️ 连续 {consecutive_errors} 次错误，尝试重连...")
                    if not await self.reconnect():
                        continue
                    consecutive_errors = 0

            await asyncio.sleep(POLL_INTERVAL)

        await self.disconnect()
        print(f"\n📊 最终统计: {self.stats}")
        print("👋 已停止")

    def stop(self):
        self._running = False
        self._write_status(force=True)

    def _write_status(self, force=False):
        """写入状态文件给 dashboard 读取"""
        now = time.time()
        if not force and now - self._last_status_write < STATUS_WRITE_INTERVAL:
            return
        self._last_status_write = now
        try:
            status = {
                "timestamp": now,
                "time_str": time.strftime("%H:%M:%S"),
                "running": self._running,
                "cdp_connected": _ws_is_open(self.ws),
                "cdp_port": self.ws_url.split(":")[2].split("/")[0] if self.ws_url else None,
                "uptime": round(now - self.start_time),
                "stats": self.stats.copy(),
                "recent_clicks": self.click_history[-10:],
            }
            with open(STATUS_FILE, "w", encoding="utf-8") as f:
                json.dump(status, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


async def main():
    agent = CdpAutoAccept()

    def on_signal(*_):
        print("\n⏹️ 收到停止信号...")
        agent.stop()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
