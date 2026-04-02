# -*- coding: utf-8 -*-
"""
飞书远程控制看门狗（心跳模式）
通过检查 .heartbeat 文件判断飞书进程是否健康运行
- 心跳超过 120 秒未更新 → 杀进程 → 重启
- 进程不存在 → 直接重启
- 同时守护 feishu_dashboard.py（状态大屏），挂了自动重启
- 同时守护 auto_accept_cdp.py（自动同意），挂了自动重启
"""
import subprocess
import time
import os
import sys
import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON_SCRIPT = os.path.join(SCRIPT_DIR, "feishu_remote.py")
DASHBOARD_SCRIPT = os.path.join(SCRIPT_DIR, "feishu_dashboard.py")
AUTO_ACCEPT_SCRIPT = os.path.join(SCRIPT_DIR, "auto_accept_cdp.py")
HEARTBEAT_FILE = os.path.join(SCRIPT_DIR, ".heartbeat")
STATUS_FILE = os.path.join(SCRIPT_DIR, "status.json")
LOG_FILE = os.path.join(SCRIPT_DIR, "watchdog.log")

# 检查间隔（秒）
CHECK_INTERVAL = 30

# 开机延迟（秒），让网络和 Antigravity 先启动
STARTUP_DELAY = 30

# 心跳超时阈值（秒），超过此时间无心跳则认为进程异常
HEARTBEAT_TIMEOUT = 120

# 日志最大行数
MAX_LOG_LINES = 500


def log(msg):
    """写日志"""
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"{ts}  {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        # 日志文件过大时截断
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > MAX_LOG_LINES:
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(lines[-400:])
    except Exception:
        pass


def get_feishu_pids():
    """获取所有 feishu_remote.py 的进程 PID"""
    pids = []
    try:
        import psutil
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                name = proc.info.get('name') or ''
                name = name.lower()
                cmdline = proc.info.get('cmdline') or []
                if "python.exe" in name and cmdline:
                    cmd_str = ' '.join(cmdline)
                    if "feishu_remote.py" in cmd_str and "watchdog" not in cmd_str:
                        pids.append(proc.info['pid'])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
    except Exception as e:
        log(f"获取 PID 失败: {e}")
    return pids


def kill_feishu():
    """杀死所有 feishu_remote.py 进程"""
    pids = get_feishu_pids()
    try:
        import psutil
        for pid in pids:
            try:
                p = psutil.Process(pid)
                p.kill()
                log(f"已杀死进程 PID={pid}")
            except Exception as e:
                log(f"杀死进程 PID={pid} 失败: {e}")
    except Exception as e:
        log(f"终止进程异常: {e}")
    return len(pids)


def get_dashboard_pids():
    """获取所有 feishu_dashboard.py 的进程 PID"""
    pids = []
    try:
        import psutil
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                name = proc.info.get('name') or ''
                name = name.lower()
                cmdline = proc.info.get('cmdline') or []
                if "python.exe" in name and cmdline:
                    cmd_str = ' '.join(cmdline)
                    if "feishu_dashboard.py" in cmd_str:
                        pids.append(proc.info['pid'])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
    except Exception as e:
        log(f"获取 dashboard PID 失败: {e}")
    return pids


def get_auto_accept_pids():
    """获取所有 auto_accept_cdp.py 的进程 PID"""
    pids = []
    try:
        import psutil
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                name = proc.info.get('name') or ''
                name = name.lower()
                cmdline = proc.info.get('cmdline') or []
                if "python.exe" in name and cmdline:
                    cmd_str = ' '.join(cmdline)
                    if "auto_accept_cdp.py" in cmd_str:
                        pids.append(proc.info['pid'])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
    except Exception as e:
        log(f"获取 auto_accept PID 失败: {e}")
    return pids


def start_dashboard():
    """启动 feishu_dashboard.py（状态大屏）"""
    log("启动 feishu_dashboard.py（状态大屏）...")
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        subprocess.Popen(
            [sys.executable, "-u", DASHBOARD_SCRIPT],
            startupinfo=startupinfo,
            cwd=SCRIPT_DIR,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        time.sleep(2)
        if get_dashboard_pids():
            log("feishu_dashboard.py 已成功启动")
            return True
        else:
            log("dashboard 启动失败，下次循环再试")
            return False
    except Exception as e:
        log(f"dashboard 启动异常: {e}")
        return False


def start_auto_accept():
    """启动 auto_accept_cdp.py（自动同意）"""
    if not os.path.exists(AUTO_ACCEPT_SCRIPT):
        return False
    log("启动 auto_accept_cdp.py（自动同意）...")
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        subprocess.Popen(
            [sys.executable, "-u", AUTO_ACCEPT_SCRIPT],
            startupinfo=startupinfo,
            cwd=SCRIPT_DIR,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        time.sleep(3)
        if get_auto_accept_pids():
            log("auto_accept_cdp.py 已成功启动")
            return True
        else:
            log("auto_accept 启动失败，下次循环再试")
            return False
    except Exception as e:
        log(f"auto_accept 启动异常: {e}")
        return False


def start_feishu():
    """启动 feishu_remote.py"""
    log("启动 feishu_remote.py...")
    # 清除旧心跳文件
    try:
        if os.path.exists(HEARTBEAT_FILE):
            os.remove(HEARTBEAT_FILE)
    except Exception:
        pass

    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        subprocess.Popen(
            [sys.executable, "-u", PYTHON_SCRIPT],
            startupinfo=startupinfo,
            cwd=SCRIPT_DIR,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        time.sleep(5)
        if get_feishu_pids():
            log("feishu_remote.py 已成功启动")
            return True
        else:
            log("启动失败，下次循环再试")
            return False
    except Exception as e:
        log(f"启动异常: {e}")
        return False


def check_heartbeat():
    """检查心跳文件状态
    
    返回:
        "ok" - 心跳正常
        "timeout" - 心跳超时（进程可能僵死）
        "no_file" - 心跳文件不存在（可能还在启动中）
    """
    if not os.path.exists(HEARTBEAT_FILE):
        return "no_file"
    try:
        with open(HEARTBEAT_FILE, "r") as f:
            ts = float(f.read().strip())
        age = time.time() - ts
        if age > HEARTBEAT_TIMEOUT:
            return "timeout"
        return "ok"
    except Exception:
        return "no_file"


def check_status_json():
    """检查 status.json 中的飞书 WS 健康状态（二级检测）
    
    返回:
        "healthy" - WS 健康
        "unhealthy" - WS 不健康（feishu_ws_healthy=False）
        "unknown" - 无法判断（文件不存在或读取失败）
    """
    if not os.path.exists(STATUS_FILE):
        return "unknown"
    try:
        import json
        with open(STATUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        # 检查 status.json 是否过期（超过 5 分钟未更新则忽略）
        ts = data.get("timestamp", 0)
        if time.time() - ts > 300:
            return "unknown"
        ws_healthy = data.get("feishu_ws_healthy")
        if ws_healthy is False:
            return "unhealthy"
        return "healthy"
    except Exception:
        return "unknown"


def check_duplicate():
    """检查是否已有看门狗在运行"""
    my_pid = os.getpid()
    try:
        result = subprocess.run(
            ["wmic", "process", "where", "name='python.exe'", "get", "processid,commandline"],
            capture_output=True, text=True, timeout=10
        )
        count = 0
        for line in result.stdout.splitlines():
            if "watchdog_feishu.py" in line:
                parts = line.strip().split()
                if parts:
                    try:
                        pid = int(parts[-1])
                        if pid != my_pid:
                            count += 1
                    except ValueError:
                        pass
        if count > 0:
            return True
    except Exception:
        pass
    return False


if __name__ == "__main__":
    log("========== 看门狗启动（心跳模式） ==========")

    # 开机延迟
    log(f"等待 {STARTUP_DELAY}s...")
    time.sleep(STARTUP_DELAY)

    # 检查重复实例
    if check_duplicate():
        log("检测到另一个看门狗实例，本实例退出")
        sys.exit(0)

    # 启动后给飞书进程一个宽限期（等前 2 个心跳周期）
    grace_period = HEARTBEAT_TIMEOUT + 60  # 首次等这么久才开始检查心跳
    start_time = time.time()
    
    log(f"开始监控（每 {CHECK_INTERVAL}s 检查，心跳超时 {HEARTBEAT_TIMEOUT}s）")

    while True:
        try:
            feishu_pids = get_feishu_pids()
            
            if not feishu_pids:
                # 进程不存在，直接启动
                log("feishu_remote.py 未运行，尝试启动...")
                start_feishu()
                start_time = time.time()  # 重置宽限期
            else:
                # 进程存在，检查心跳
                elapsed = time.time() - start_time
                if elapsed > grace_period:
                    hb_status = check_heartbeat()
                    if hb_status == "timeout":
                        log(f"心跳超时！进程可能僵死（PID: {feishu_pids}），杀死并重启...")
                        kill_feishu()
                        time.sleep(3)
                        start_feishu()
                        start_time = time.time()
                    elif hb_status == "no_file":
                        log(f"心跳文件不存在（PID: {feishu_pids}），可能还在初始化...")
                        # 不做重启，继续观察
            # === 顺便检查 Dashboard 进程 ===
            if not get_dashboard_pids():
                log("feishu_dashboard.py 未运行，尝试启动...")
                start_dashboard()

            # === 顺便检查 Auto Accept 进程 ===
            if not get_auto_accept_pids():
                log("auto_accept_cdp.py 未运行，尝试启动...")
                start_auto_accept()

        except Exception as e:
            log(f"监控异常: {e}")

        time.sleep(CHECK_INTERVAL)
