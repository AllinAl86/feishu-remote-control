# -*- coding: utf-8 -*-
"""
飞书远控 - 系统托盘图标（增强版）
右下角常驻小图标，实时显示服务状态，支持一键打开大屏
增强功能：
- 检测 status.json 过期（进程僵死/已退出）
- 关键状态变化时弹出 Windows 气泡通知
- 自动监控看门狗进程，挂了自动拉起
"""
import os
import sys
import json
import time
import threading
import webbrowser
import socket
import subprocess

from PIL import Image, ImageDraw, ImageFont
import pystray
from pystray import MenuItem as Item

# ===================== 配置 =====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = os.path.join(BASE_DIR, "status.json")
LOG_FILE = os.path.join(BASE_DIR, "debug.log")
WATCHDOG_SCRIPT = os.path.join(BASE_DIR, "watchdog_feishu.py")
DASHBOARD_URL = "http://127.0.0.1:8990"
POLL_INTERVAL = 5  # 状态轮询间隔（秒）
APP_NAME = "飞书远控"

# 过期判定阈值
STATUS_STALE_THRESHOLD = 120  # status.json 超过此秒数未更新 → 进程可能已死
WATCHDOG_CHECK_INTERVAL = 60  # 每隔多少秒检查一次看门狗
# ================================================


def create_icon_image(cdp_ok=False, feishu_ok=False, processing=False, stale=False):
    """动态生成托盘图标

    图标设计：64x64 正方形
    - 底色圆圈表示整体状态（绿/黄/红/灰）
    - 中间画 "飞" 字
    - 右下角小圆点表示 CDP 状态
    """
    size = 64
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 整体状态颜色
    if stale:
        bg_color = (107, 114, 128)       # 灰色 - 进程已死/status过期
    elif cdp_ok and feishu_ok:
        if processing:
            bg_color = (59, 130, 246)    # 蓝色 - 处理中
        else:
            bg_color = (34, 197, 94)     # 绿色 - 一切正常
    elif cdp_ok or feishu_ok:
        bg_color = (234, 179, 8)         # 黄色 - 部分连接
    else:
        bg_color = (239, 68, 68)         # 红色 - 全部断开

    # 画圆形底色
    margin = 2
    draw.ellipse(
        [margin, margin, size - margin, size - margin],
        fill=bg_color
    )

    # 画中心文字 "飞" 或 "F"
    try:
        font = ImageFont.truetype("msyh.ttc", 30)
        text = "飞"
    except Exception:
        try:
            font = ImageFont.truetype("arial.ttf", 28)
        except Exception:
            font = ImageFont.load_default()
        text = "F"

    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (size - tw) // 2
    ty = (size - th) // 2 - 2
    draw.text((tx, ty), text, fill=(255, 255, 255), font=font)

    # 右下角小圆点: CDP 状态
    dot_r = 8
    dot_x = size - dot_r * 2 - 2
    dot_y = size - dot_r * 2 - 2
    if stale:
        dot_color = (107, 114, 128)  # 灰色
    else:
        dot_color = (34, 197, 94) if cdp_ok else (239, 68, 68)
    draw.ellipse(
        [dot_x, dot_y, dot_x + dot_r * 2, dot_y + dot_r * 2],
        fill=dot_color,
        outline=(255, 255, 255),
        width=2
    )

    return img


def read_status():
    """读取服务状态（优先 status.json，回退到日志推断）"""
    status = {
        "hostname": socket.gethostname(),
        "cdp_connected": False,
        "feishu_connected": False,
        "is_processing": False,
        "restarting": False,
        "queue_size": 0,
        "time_str": "",
        "timestamp": 0,
        "stale": True,  # 默认视为过期
    }

    # 1. 尝试读 status.json
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if data.get("hostname"):
                status.update(data)
                # 检查是否过期
                ts = data.get("timestamp", 0)
                age = time.time() - ts
                status["stale"] = age > STATUS_STALE_THRESHOLD
                status["status_age"] = age
                return status
        except Exception:
            pass

    # 2. 回退: 从日志推断
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE, 'rb') as f:
                f.seek(0, 2)
                end = f.tell()
                f.seek(max(0, end - 32 * 1024))
                tail = f.read().decode('utf-8', errors='replace')

            last_ok = max(tail.rfind('CDP 连接成功'), tail.rfind('CDP 自动重连成功'), tail.rfind('CDP 重连成功'))
            last_fail = max(tail.rfind('CDP 连接失败'), tail.rfind('CDP 断开'), tail.rfind('WebSocket reader 异常'))
            status["cdp_connected"] = last_ok > last_fail and last_ok >= 0
            status["feishu_connected"] = 'connected to wss://' in tail
            status["time_str"] = time.strftime('%Y-%m-%d %H:%M:%S')
            status["stale"] = True  # 日志推断模式始终标记为不确定
        except Exception:
            pass

    return status


def build_tooltip(status):
    """构建鼠标悬停提示文本"""
    parts = [f"飞书远控 [{status.get('hostname', '?')}]"]

    if status.get("stale"):
        parts.append("⚠ 状态数据过期，进程可能已退出")
    else:
        cdp = "✓" if status.get("cdp_connected") else "✗"
        feishu = "✓" if status.get("feishu_connected") else "✗"
        parts.append(f"CDP:{cdp}  飞书:{feishu}")

        q = status.get("queue_size", 0)
        if status.get("restarting"):
            parts.append("状态: 重启中...")
        elif status.get("is_processing"):
            parts.append(f"状态: 处理中 (队列:{q})")
        else:
            parts.append(f"状态: 空闲 (队列:{q})")

    if status.get("time_str"):
        parts.append(status["time_str"])

    return "\n".join(parts)


def is_watchdog_running():
    """检查看门狗进程是否在运行"""
    try:
        import psutil
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                name = (proc.info.get('name') or '').lower()
                cmdline = proc.info.get('cmdline') or []
                if 'python' in name and cmdline:
                    cmd_str = ' '.join(cmdline)
                    if 'watchdog_feishu.py' in cmd_str:
                        return True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
    except ImportError:
        # psutil 不可用，用 wmic 回退
        try:
            result = subprocess.run(
                ["wmic", "process", "where", "name='python.exe'", "get", "commandline"],
                capture_output=True, text=True, timeout=10
            )
            for line in result.stdout.splitlines():
                if 'watchdog_feishu.py' in line:
                    return True
        except Exception:
            pass
    except Exception:
        pass
    return False


def start_watchdog():
    """启动看门狗进程"""
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        subprocess.Popen(
            [sys.executable.replace('pythonw.exe', 'python.exe'), "-u", WATCHDOG_SCRIPT],
            startupinfo=startupinfo,
            cwd=BASE_DIR,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return True
    except Exception as e:
        return False


class TrayApp:
    def __init__(self):
        self.status = read_status()
        self.icon = None
        self._running = True
        # 状态跟踪（用于检测变化并发通知）
        self._prev_cdp = None
        self._prev_feishu = None
        self._prev_stale = None
        self._prev_watchdog = None
        # 看门狗检查计时
        self._last_watchdog_check = 0
        self._watchdog_running = False

    def on_open_dashboard(self, icon, item):
        """打开大屏网页"""
        webbrowser.open(DASHBOARD_URL)

    def on_refresh(self, icon, item):
        """手动刷新状态"""
        self.status = read_status()
        self._update_icon()
        self._notify("手动刷新", build_tooltip(self.status))

    def on_restart_watchdog(self, icon, item):
        """手动重启看门狗"""
        if start_watchdog():
            self._notify("看门狗已启动", "飞书看门狗已手动启动")
        else:
            self._notify("启动失败", "看门狗启动失败，请检查日志")

    def on_exit(self, icon, item):
        """退出"""
        self._running = False
        icon.stop()

    def _status_text(self, label, ok):
        return f"{'🟢' if ok else '🔴'} {label}: {'已连接' if ok else '未连接'}"

    def _notify(self, title, message):
        """发送 Windows 气泡通知"""
        if self.icon is None:
            return
        try:
            self.icon.notify(message, title=f"飞书远控 - {title}")
        except Exception:
            pass

    def _check_state_transitions(self):
        """检测状态变化并发送通知"""
        s = self.status
        cdp = s.get("cdp_connected", False)
        feishu = s.get("feishu_connected", False)
        stale = s.get("stale", True)

        # 首次运行不发通知（只记录初始状态）
        if self._prev_cdp is None:
            self._prev_cdp = cdp
            self._prev_feishu = feishu
            self._prev_stale = stale
            return

        # 进程僵死/退出检测
        if stale and not self._prev_stale:
            self._notify("⚠ 进程可能已退出",
                         "status.json 已过期，飞书远程控制进程可能已崩溃。\n看门狗应会自动重启。")

        # 进程恢复
        if not stale and self._prev_stale:
            self._notify("✅ 进程已恢复", "飞书远程控制已重新上线")

        # 飞书连接变化
        if not stale:
            if not feishu and self._prev_feishu:
                self._notify("⚠ 飞书断开", "飞书 WebSocket 连接已断开，等待重连...")
            elif feishu and not self._prev_feishu and not self._prev_stale:
                self._notify("✅ 飞书已连接", "飞书 WebSocket 连接已恢复")

            # CDP 连接变化
            if not cdp and self._prev_cdp:
                self._notify("⚠ CDP 断开", "Antigravity CDP 连接已断开")
            elif cdp and not self._prev_cdp and not self._prev_stale:
                self._notify("✅ CDP 已连接", "Antigravity CDP 连接已恢复")

        self._prev_cdp = cdp
        self._prev_feishu = feishu
        self._prev_stale = stale

    def _check_watchdog(self):
        """定期检查看门狗是否在运行，不在则自动拉起"""
        now = time.time()
        if now - self._last_watchdog_check < WATCHDOG_CHECK_INTERVAL:
            return
        self._last_watchdog_check = now

        running = is_watchdog_running()

        if not running and self._watchdog_running:
            # 看门狗刚掉了
            self._notify("⚠ 看门狗已停止", "看门狗进程已退出，正在自动重启...")
            if start_watchdog():
                time.sleep(3)
                running = is_watchdog_running()
                if running:
                    self._notify("✅ 看门狗已恢复", "看门狗已自动重启成功")

        elif not running and not self._watchdog_running:
            # 启动时就没有看门狗，尝试拉起
            if start_watchdog():
                time.sleep(3)
                running = is_watchdog_running()

        self._watchdog_running = running

    def _update_icon(self):
        """更新图标和提示"""
        if self.icon is None:
            return
        s = self.status
        self.icon.icon = create_icon_image(
            cdp_ok=s.get("cdp_connected", False),
            feishu_ok=s.get("feishu_connected", False),
            processing=s.get("is_processing", False),
            stale=s.get("stale", True),
        )
        self.icon.title = build_tooltip(s)

    def _poll_loop(self):
        """后台轮询状态"""
        while self._running:
            try:
                self.status = read_status()
                self._check_state_transitions()
                self._check_watchdog()
                self._update_icon()
            except Exception:
                pass
            time.sleep(POLL_INTERVAL)

    def _build_menu(self):
        """构建右键菜单"""
        return pystray.Menu(
            Item(
                f"📊 打开状态大屏",
                self.on_open_dashboard,
                default=True,
            ),
            pystray.Menu.SEPARATOR,
            Item(
                lambda text: self._status_text("CDP", self.status.get("cdp_connected", False)),
                None,
                enabled=False,
            ),
            Item(
                lambda text: self._status_text("飞书", self.status.get("feishu_connected", False)),
                None,
                enabled=False,
            ),
            Item(
                lambda text: f"🐕 看门狗: {'运行中' if self._watchdog_running else '未运行 ⚠'}",
                None,
                enabled=False,
            ),
            Item(
                lambda text: f"📦 队列: {self.status.get('queue_size', 0)} 个任务",
                None,
                enabled=False,
            ),
            Item(
                lambda text: (
                    f"⏱ 状态更新: {int(self.status.get('status_age', 9999))}秒前"
                    if not self.status.get("stale") else
                    "⚠ 状态已过期"
                ),
                None,
                enabled=False,
            ),
            pystray.Menu.SEPARATOR,
            Item("🔄 刷新状态", self.on_refresh),
            Item("🐕 重启看门狗", self.on_restart_watchdog),
            Item("❌ 退出", self.on_exit),
        )

    def run(self):
        """启动托盘应用"""
        img = create_icon_image(
            cdp_ok=self.status.get("cdp_connected", False),
            feishu_ok=self.status.get("feishu_connected", False),
            stale=self.status.get("stale", True),
        )

        self.icon = pystray.Icon(
            name="feishu_remote",
            icon=img,
            title=build_tooltip(self.status),
            menu=self._build_menu(),
        )

        # 启动后台轮询
        poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        poll_thread.start()

        self.icon.run()


if __name__ == "__main__":
    app = TrayApp()
    app.run()
