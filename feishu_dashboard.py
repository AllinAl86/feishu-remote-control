import os
import json
import time
import datetime
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Fix Windows GBK console encoding
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = os.path.join(BASE_DIR, "status.json")
LOG_FILE = os.path.join(BASE_DIR, "debug.log")
HEARTBEAT_FILE = os.path.join(BASE_DIR, ".heartbeat")
SCHEDULED_TASKS_FILE = os.path.join(BASE_DIR, "scheduled_tasks.json")
SCHEDULED_HISTORY_FILE = os.path.join(BASE_DIR, "scheduled_tasks_history.json")
AUTO_ACCEPT_STATUS_FILE = os.path.join(BASE_DIR, "auto_accept_status.json")
PORT = 8990

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>飞书远控状态大屏</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
    <style>
        *{margin:0;padding:0;box-sizing:border-box}
        body{background:#0a0e1a;color:#e2e8f0;font-family:'Inter',system-ui,sans-serif;min-height:100vh}

        /* Animated gradient background */
        body::before{content:'';position:fixed;top:0;left:0;right:0;bottom:0;
            background:radial-gradient(ellipse at 20% 50%,rgba(56,189,248,0.08) 0%,transparent 50%),
                        radial-gradient(ellipse at 80% 20%,rgba(139,92,246,0.06) 0%,transparent 50%),
                        radial-gradient(ellipse at 50% 80%,rgba(16,185,129,0.05) 0%,transparent 50%);
            pointer-events:none;z-index:0}

        .container{max-width:1400px;margin:0 auto;padding:24px 32px;position:relative;z-index:1}

        /* Header */
        .header{display:flex;align-items:center;justify-content:space-between;margin-bottom:28px}
        .header h1{font-size:28px;font-weight:700;background:linear-gradient(135deg,#38bdf8,#818cf8,#34d399);
            -webkit-background-clip:text;-webkit-text-fill-color:transparent;letter-spacing:-0.5px}
        .header-right{display:flex;align-items:center;gap:16px}
        .connection-badge{display:flex;align-items:center;gap:8px;padding:6px 14px;border-radius:20px;
            background:rgba(30,41,59,0.6);border:1px solid rgba(255,255,255,0.08);font-size:13px;font-weight:500}
        .pulse-dot{position:relative;width:10px;height:10px}
        .pulse-dot .ring{position:absolute;inset:0;border-radius:50%;animation:pulse-ring 2s ease-out infinite}
        .pulse-dot .core{position:absolute;inset:2px;border-radius:50%}
        .pulse-dot.green .ring{background:rgba(74,222,128,0.4)}
        .pulse-dot.green .core{background:#4ade80}
        .pulse-dot.amber .ring{background:rgba(251,191,36,0.4)}
        .pulse-dot.amber .core{background:#fbbf24}
        .pulse-dot.red .ring{background:rgba(248,113,113,0.3)}
        .pulse-dot.red .core{background:#f87171}
        @keyframes pulse-ring{0%{transform:scale(1);opacity:1}100%{transform:scale(2.2);opacity:0}}
        .update-time{font-size:12px;color:#64748b;font-family:'JetBrains Mono',monospace}

        /* Stats Grid */
        .stats-grid{display:grid;grid-template-columns:repeat(6,1fr);gap:16px;margin-bottom:24px}
        @media(max-width:1100px){.stats-grid{grid-template-columns:repeat(3,1fr)}}
        @media(max-width:700px){.stats-grid{grid-template-columns:repeat(2,1fr)}}

        .stat-card{background:rgba(15,23,42,0.6);backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,0.06);
            border-radius:16px;padding:20px;transition:all 0.3s ease;position:relative}
        .stat-card:hover{border-color:rgba(255,255,255,0.15);transform:translateY(-2px);
            box-shadow:0 8px 32px rgba(0,0,0,0.3)}
        .stat-card::after{content:'';position:absolute;top:0;left:0;right:0;height:2px;border-radius:16px 16px 0 0}
        .stat-card.blue::after{background:linear-gradient(90deg,#38bdf8,#818cf8)}
        .stat-card.green::after{background:linear-gradient(90deg,#34d399,#4ade80)}
        .stat-card.purple::after{background:linear-gradient(90deg,#a78bfa,#c084fc)}
        .stat-card.amber::after{background:linear-gradient(90deg,#fbbf24,#f59e0b)}
        .stat-card.rose::after{background:linear-gradient(90deg,#fb7185,#f43f5e)}
        .stat-label{font-size:12px;color:#94a3b8;text-transform:uppercase;letter-spacing:1px;font-weight:600;margin-bottom:10px;display:flex;align-items:center;gap:6px}
        .stat-value{font-size:22px;font-weight:700;line-height:1.2}
        .stat-sub{font-size:11px;color:#64748b;margin-top:6px;font-family:'JetBrains Mono',monospace}

        /* Tooltip */
        .info-tip{position:relative;display:inline-flex;align-items:center;cursor:help}
        .info-tip .tip-icon{width:14px;height:14px;border-radius:50%;background:rgba(148,163,184,0.15);color:#64748b;
            font-size:9px;display:inline-flex;align-items:center;justify-content:center;font-style:normal;
            border:1px solid rgba(148,163,184,0.2);transition:all 0.2s;flex-shrink:0}
        .info-tip:hover .tip-icon{background:rgba(56,189,248,0.2);color:#38bdf8;border-color:rgba(56,189,248,0.3)}
        .info-tip .tip-text{visibility:hidden;opacity:0;position:absolute;bottom:calc(100% + 8px);left:50%;transform:translateX(-50%);
            background:#1e293b;color:#cbd5e1;font-size:11px;padding:8px 12px;border-radius:8px;white-space:nowrap;
            border:1px solid rgba(255,255,255,0.1);box-shadow:0 4px 16px rgba(0,0,0,0.4);
            transition:opacity 0.2s,visibility 0.2s;z-index:100;text-transform:none;letter-spacing:0;font-weight:400;line-height:1.4}
        .info-tip .tip-text::after{content:'';position:absolute;top:100%;left:50%;transform:translateX(-50%);
            border:5px solid transparent;border-top-color:#1e293b}
        .info-tip:hover .tip-text{visibility:visible;opacity:1}

        /* Two-column layout */
        .main-grid{display:grid;grid-template-columns:1fr 380px;gap:20px}
        @media(max-width:1000px){.main-grid{grid-template-columns:1fr}}

        /* Panel */
        .panel{background:rgba(15,23,42,0.6);backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,0.06);
            border-radius:16px}
        .panel-header{padding:14px 20px;border-bottom:1px solid rgba(255,255,255,0.06);
            display:flex;justify-content:space-between;align-items:center;
            background:rgba(30,41,59,0.4);border-radius:16px 16px 0 0}
        .panel-header h3{font-size:14px;font-weight:600;color:#e2e8f0}
        .panel-header .badge{font-size:11px;padding:2px 8px;border-radius:8px;font-weight:600;
            background:rgba(56,189,248,0.15);color:#38bdf8}
        .panel-body{padding:16px 20px}

        /* Log container */
        .log-container{height:420px;overflow-y:auto;font-family:'JetBrains Mono',monospace;font-size:12px;
            line-height:1.8;color:#94a3b8;white-space:pre-wrap;word-break:break-all}
        .log-container::-webkit-scrollbar{width:6px}
        .log-container::-webkit-scrollbar-track{background:transparent}
        .log-container::-webkit-scrollbar-thumb{background:#334155;border-radius:3px}

        /* Schedule list */
        .schedule-list{max-height:500px;overflow-y:auto}
        .schedule-list::-webkit-scrollbar{width:5px}
        .schedule-list::-webkit-scrollbar-thumb{background:#334155;border-radius:3px}
        .schedule-item{padding:12px 0;border-bottom:1px solid rgba(255,255,255,0.04);
            transition:background 0.2s;cursor:pointer}
        .schedule-item:last-child{border-bottom:none}
        .schedule-item:hover{background:rgba(255,255,255,0.02);border-radius:8px;padding-left:8px;padding-right:8px}
        .schedule-top{display:flex;justify-content:space-between;align-items:center;margin-bottom:4px}
        .schedule-name{font-size:13px;font-weight:600;color:#e2e8f0}
        .schedule-time{font-size:12px;font-family:'JetBrains Mono',monospace;color:#818cf8;font-weight:500}
        .schedule-meta{font-size:11px;color:#64748b;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
        .tag{display:inline-flex;align-items:center;padding:1px 7px;border-radius:6px;font-size:10px;font-weight:600}
        .tag.on{background:rgba(74,222,128,0.12);color:#4ade80}
        .tag.off{background:rgba(248,113,113,0.12);color:#f87171}
        .tag.weekday{background:rgba(139,92,246,0.12);color:#a78bfa}
        .tag.done{background:rgba(56,189,248,0.12);color:#38bdf8}
        .tag.next{background:rgba(251,191,36,0.12);color:#fbbf24}
        .tag.missed{background:rgba(248,113,113,0.12);color:#f87171}

        /* Schedule action buttons */
        .schedule-actions{display:flex;gap:6px;align-items:center;margin-left:auto}
        .btn-icon{width:28px;height:28px;border:none;border-radius:8px;cursor:pointer;
            display:inline-flex;align-items:center;justify-content:center;font-size:13px;
            transition:all 0.2s;background:rgba(255,255,255,0.05);color:#94a3b8}
        .btn-icon:hover{background:rgba(255,255,255,0.12);color:#e2e8f0;transform:scale(1.1)}
        .btn-icon.danger:hover{background:rgba(248,113,113,0.2);color:#f87171}
        /* Toggle switch */
        .toggle{position:relative;width:36px;height:20px;cursor:pointer;flex-shrink:0}
        .toggle input{opacity:0;width:0;height:0}
        .toggle .slider{position:absolute;inset:0;border-radius:20px;background:rgba(248,113,113,0.3);
            transition:all 0.3s;border:1px solid rgba(255,255,255,0.08)}
        .toggle .slider::before{content:'';position:absolute;width:14px;height:14px;border-radius:50%;
            left:2px;bottom:2px;background:#f87171;transition:all 0.3s}
        .toggle input:checked+.slider{background:rgba(74,222,128,0.3);border-color:rgba(74,222,128,0.3)}
        .toggle input:checked+.slider::before{transform:translateX(16px);background:#4ade80}
        /* Add task btn */
        .btn-add{display:flex;align-items:center;gap:6px;padding:6px 14px;border:1px dashed rgba(255,255,255,0.12);
            border-radius:10px;background:transparent;color:#64748b;font-size:12px;cursor:pointer;
            transition:all 0.25s;width:100%;justify-content:center;margin-top:8px}
        .btn-add:hover{border-color:rgba(56,189,248,0.4);color:#38bdf8;background:rgba(56,189,248,0.06)}

        /* Modal overlay */
        .modal-overlay{position:fixed;inset:0;background:rgba(0,0,0,0.65);backdrop-filter:blur(6px);
            z-index:1000;display:none;align-items:center;justify-content:center;animation:fadeIn 0.2s}
        .modal-overlay.show{display:flex}
        @keyframes fadeIn{from{opacity:0}to{opacity:1}}
        @keyframes slideUp{from{transform:translateY(30px);opacity:0}to{transform:translateY(0);opacity:1}}
        .modal{background:rgba(15,23,42,0.95);backdrop-filter:blur(24px);border:1px solid rgba(255,255,255,0.1);
            border-radius:20px;width:580px;max-width:95vw;max-height:90vh;overflow-y:auto;
            box-shadow:0 24px 80px rgba(0,0,0,0.5);animation:slideUp 0.25s ease-out}
        .modal-header{padding:20px 24px 16px;border-bottom:1px solid rgba(255,255,255,0.06);
            display:flex;justify-content:space-between;align-items:center}
        .modal-header h2{font-size:18px;font-weight:700;color:#e2e8f0}
        .modal-close{width:32px;height:32px;border:none;border-radius:8px;background:rgba(255,255,255,0.06);
            color:#94a3b8;font-size:18px;cursor:pointer;display:flex;align-items:center;justify-content:center;
            transition:all 0.2s}
        .modal-close:hover{background:rgba(248,113,113,0.2);color:#f87171}
        .modal-body{padding:20px 24px}
        .form-group{margin-bottom:18px}
        .form-group label{display:block;font-size:12px;color:#94a3b8;text-transform:uppercase;
            letter-spacing:0.8px;font-weight:600;margin-bottom:6px}
        .form-input{width:100%;padding:10px 14px;background:rgba(30,41,59,0.6);border:1px solid rgba(255,255,255,0.1);
            border-radius:10px;color:#e2e8f0;font-size:14px;font-family:'Inter',sans-serif;
            transition:border-color 0.2s;outline:none}
        .form-input:focus{border-color:rgba(56,189,248,0.5);box-shadow:0 0 0 3px rgba(56,189,248,0.1)}
        .form-input::placeholder{color:#475569}
        textarea.form-input{min-height:100px;resize:vertical;font-size:13px;line-height:1.6}
        .form-row{display:grid;grid-template-columns:1fr 1fr;gap:14px}
        .form-select{appearance:none;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%2394a3b8' stroke-width='2'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");
            background-repeat:no-repeat;background-position:right 12px center;padding-right:32px}
        .weekday-picker{display:flex;gap:6px;flex-wrap:wrap}
        .weekday-btn{padding:6px 12px;border-radius:8px;border:1px solid rgba(255,255,255,0.1);
            background:rgba(30,41,59,0.4);color:#94a3b8;font-size:12px;cursor:pointer;
            transition:all 0.2s;font-weight:500}
        .weekday-btn.active{background:rgba(139,92,246,0.2);border-color:rgba(139,92,246,0.4);color:#a78bfa}
        .weekday-btn:hover{border-color:rgba(255,255,255,0.2)}
        .modal-footer{padding:16px 24px 20px;display:flex;justify-content:flex-end;gap:10px;
            border-top:1px solid rgba(255,255,255,0.06)}
        .btn{padding:8px 20px;border-radius:10px;border:none;font-size:13px;font-weight:600;
            cursor:pointer;transition:all 0.2s}
        .btn-secondary{background:rgba(255,255,255,0.08);color:#94a3b8}
        .btn-secondary:hover{background:rgba(255,255,255,0.14);color:#e2e8f0}
        .btn-primary{background:linear-gradient(135deg,#38bdf8,#818cf8);color:#fff}
        .btn-primary:hover{opacity:0.9;transform:translateY(-1px);box-shadow:0 4px 16px rgba(56,189,248,0.3)}
        .btn-danger{background:rgba(248,113,113,0.15);color:#f87171}
        .btn-danger:hover{background:rgba(248,113,113,0.25)}
        .toast{position:fixed;bottom:24px;right:24px;padding:12px 20px;border-radius:12px;
            font-size:13px;font-weight:500;z-index:2000;transform:translateY(80px);opacity:0;
            transition:all 0.3s ease}
        .toast.show{transform:translateY(0);opacity:1}
        .toast.success{background:rgba(74,222,128,0.15);color:#4ade80;border:1px solid rgba(74,222,128,0.2)}
        .toast.error{background:rgba(248,113,113,0.15);color:#f87171;border:1px solid rgba(248,113,113,0.2)}

        /* Recent messages */
        .msg-item{padding:10px 0;border-bottom:1px solid rgba(255,255,255,0.04)}
        .msg-item:last-child{border-bottom:none}
        .msg-time{font-size:11px;color:#64748b;font-family:'JetBrains Mono',monospace}
        .msg-text{font-size:12px;color:#cbd5e1;margin-top:2px;line-height:1.5;
            overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
        .msg-type{font-size:10px;padding:1px 6px;border-radius:4px;font-weight:600;margin-left:6px}
        .msg-type.cmd{background:rgba(139,92,246,0.15);color:#a78bfa}
        .msg-type.msg{background:rgba(56,189,248,0.15);color:#38bdf8}
        .msg-type.schedule{background:rgba(251,191,36,0.15);color:#fbbf24}

        /* Feishu WS detail */
        .ws-detail{display:grid;grid-template-columns:1fr 1fr;gap:8px}
        .ws-item{padding:8px 12px;background:rgba(30,41,59,0.4);border-radius:10px;border:1px solid rgba(255,255,255,0.04)}
        .ws-item .label{font-size:10px;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:4px}
        .ws-item .val{font-size:14px;font-weight:600}

        /* Tooltip */
        [data-tip]{position:relative;cursor:help}
        [data-tip]:hover::after{content:attr(data-tip);position:absolute;bottom:calc(100% + 6px);left:50%;
            transform:translateX(-50%);padding:6px 10px;background:#1e293b;border:1px solid rgba(255,255,255,0.1);
            border-radius:8px;font-size:11px;white-space:nowrap;z-index:10;color:#e2e8f0}
    </style>
</head>
<body>
    <div class="container">
        <!-- Header -->
        <div class="header">
            <h1>🦞 飞书远控状态大屏</h1>
            <div class="header-right">
                <span class="update-time" id="v-time">--:--:--</span>
                <div class="connection-badge" id="connection-badge">
                    <div class="pulse-dot green"><div class="ring"></div><div class="core"></div></div>
                    <span>连接中...</span>
                </div>
            </div>
        </div>

        <!-- Stats Cards -->
        <div class="stats-grid">
            <div class="stat-card blue">
                <div class="stat-label">🖥️ 主机 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">运行 Antigravity 的计算机名称</span></span></div>
                <div class="stat-value" id="v-hostname">-</div>
                <div class="stat-sub" id="v-uptime">-</div>
            </div>
            <div class="stat-card green">
                <div class="stat-label">🔌 CDP 连接 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">Chrome DevTools Protocol 连接状态<br>用于远程控制 Antigravity IDE</span></span></div>
                <div class="stat-value" id="v-cdp">-</div>
                <div class="stat-sub" id="v-cdp-sub">-</div>
            </div>
            <div class="stat-card purple">
                <div class="stat-label">📦 积压队列 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">等待处理的飞书消息数量<br>数字过大说明任务堆积，可用 /clear 清空</span></span></div>
                <div class="stat-value" id="v-queue">-</div>
                <div class="stat-sub" id="v-queue-sub">-</div>
            </div>
            <div class="stat-card amber">
                <div class="stat-label">🐕 运行状态 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">看门狗进程监控状态<br>空闲 = 等待任务 · 处理中 = 正在执行</span></span></div>
                <div class="stat-value" id="v-state">-</div>
                <div class="stat-sub" id="v-state-sub">-</div>
            </div>
            <div class="stat-card rose">
                <div class="stat-label">💓 心跳 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">feishu_remote.py 进程心跳<br>超过 120s 无更新 = 进程可能已死</span></span></div>
                <div class="stat-value" id="v-heartbeat">-</div>
                <div class="stat-sub" id="v-heartbeat-sub">-</div>
            </div>
            <div class="stat-card" style="position:relative">
                <div style="position:absolute;top:0;left:0;right:0;height:2px;border-radius:16px 16px 0 0;background:linear-gradient(90deg,#06b6d4,#22d3ee)"></div>
                <div class="stat-label">🤖 自动同意 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">自动点击 Agent 确认按钮<br>run / accept / allow 等，无需人工干预</span></span></div>
                <div class="stat-value" id="v-aa-status">-</div>
                <div class="stat-sub" id="v-aa-sub">-</div>
            </div>
        </div>

        <!-- Main Content -->
        <div class="main-grid">
            <!-- Left: Logs + WS Detail -->
            <div style="display:flex;flex-direction:column;gap:20px">
                <!-- Feishu WS Detail -->
                <div class="panel">
                    <div class="panel-header">
                        <h3>📡 飞书 WebSocket 状态 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">飞书消息通道连接详情。全绿 = 正常，出现红色说明<br>飞书断联中，消息无法收发，等待自动重连</span></span></h3>
                        <span class="badge" id="v-ws-badge">-</span>
                    </div>
                    <div class="panel-body">
                        <div class="ws-detail">
                            <div class="ws-item">
                                <div class="label">WS 连接</div>
                                <div class="val" id="v-ws-conn">-</div>
                            </div>
                            <div class="ws-item">
                                <div class="label">健康状态</div>
                                <div class="val" id="v-ws-health">-</div>
                            </div>
                            <div class="ws-item">
                                <div class="label">最后事件</div>
                                <div class="val" id="v-ws-last-event">-</div>
                            </div>
                            <div class="ws-item">
                                <div class="label">死亡检测</div>
                                <div class="val" id="v-ws-dead">-</div>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- Recent Messages -->
                <div class="panel">
                    <div class="panel-header">
                        <h3>💬 最近消息 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">最近收到的飞书指令和定时任务<br>可确认消息是否正常到达和执行</span></span></h3>
                        <span class="badge" id="v-msg-count">0</span>
                    </div>
                    <div class="panel-body" style="padding:8px 20px;max-height:200px;overflow-y:auto">
                        <div id="v-messages"><div style="color:#64748b;font-size:13px">加载中...</div></div>
                    </div>
                </div>

                <!-- Logs -->
                <div class="panel" style="flex:1">
                    <div class="panel-header">
                        <h3>📋 实时日志 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">feishu_remote.py 运行日志实时滚动<br>报错时查看这里定位问题原因</span></span></h3>
                        <span class="badge" id="v-log-lines">-</span>
                    </div>
                    <div class="panel-body">
                        <pre id="v-logs" class="log-container">加载中...</pre>
                    </div>
                </div>
            </div>

            <!-- Right: Scheduled Tasks + Auto Accept -->
            <div style="display:flex;flex-direction:column;gap:20px">
                <!-- Auto Accept Panel -->
                <div class="panel">
                    <div class="panel-header">
                        <h3>🤖 自动同意 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">自动点击 Agent 弹出的确认按钮<br>✅ 同意次数 = 实际帮你点了多少次<br>运行时无需关注，数字上涨说明在工作</span></span></h3>
                        <span class="badge" id="v-aa-badge">-</span>
                    </div>
                    <div class="panel-body">
                        <div class="ws-detail">
                            <div class="ws-item">
                                <div class="label">CDP 连接</div>
                                <div class="val" id="v-aa-cdp">-</div>
                            </div>
                            <div class="ws-item">
                                <div class="label">同意次数</div>
                                <div class="val" id="v-aa-clicks">-</div>
                            </div>
                            <div class="ws-item">
                                <div class="label">轮询次数</div>
                                <div class="val" id="v-aa-cycles">-</div>
                            </div>
                            <div class="ws-item">
                                <div class="label">运行时长</div>
                                <div class="val" id="v-aa-uptime">-</div>
                            </div>
                        </div>
                        <div style="margin-top:12px">
                            <div style="font-size:11px;color:#64748b;text-transform:uppercase;letter-spacing:0.5px;margin-bottom:6px;font-weight:600">最近点击</div>
                            <div id="v-aa-history" style="font-size:12px;color:#94a3b8;font-family:'JetBrains Mono',monospace;max-height:120px;overflow-y:auto">
                                <span style="color:#475569">暂无记录</span>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- Scheduled Tasks -->
                <div class="panel" style="flex:1">
                <div class="panel-header">
                    <h3>⏰ 定时任务 <span class="info-tip"><i class="tip-icon">i</i><span class="tip-text">每日自动触发的计划任务列表<br>点击任务可编辑，开关可快速切换</span></span></h3>
                    <span class="badge" id="v-task-count">-</span>
                </div>
                <div class="panel-body schedule-list" id="v-schedules">
                    <div style="color:#64748b;font-size:13px">加载中...</div>
                </div>
                <div style="padding:0 20px 16px">
                    <button class="btn-add" onclick="openAddTask()">＋ 添加定时任务</button>
                </div>
                </div>
            </div>
        </div>
    </div>

    <!-- Edit Task Modal -->
    <div class="modal-overlay" id="taskModal">
        <div class="modal">
            <div class="modal-header">
                <h2 id="modalTitle">编辑定时任务</h2>
                <button class="modal-close" onclick="closeModal()">&times;</button>
            </div>
            <div class="modal-body">
                <input type="hidden" id="editIndex" value="-1">
                <div class="form-group">
                    <label>任务名称</label>
                    <input type="text" class="form-input" id="editName" placeholder="如: 每日秘书早安提醒">
                </div>
                <div class="form-row">
                    <div class="form-group">
                        <label>执行时间</label>
                        <input type="time" class="form-input" id="editTime" value="09:00">
                    </div>
                    <div class="form-group">
                        <label>执行频率</label>
                        <select class="form-input form-select" id="editFreq" onchange="onFreqChange()">
                            <option value="daily">每天</option>
                            <option value="weekdays">工作日</option>
                            <option value="weekday">指定星期</option>
                            <option value="monthday">每月指定日</option>
                        </select>
                    </div>
                </div>
                <div class="form-group" id="weekdayPickerGroup" style="display:none">
                    <label>选择星期</label>
                    <div class="weekday-picker" id="weekdayPicker"></div>
                </div>
                <div class="form-group" id="monthdayGroup" style="display:none">
                    <label>每月第几日</label>
                    <input type="number" class="form-input" id="editMonthday" min="1" max="31" value="1">
                </div>
                <div class="form-group">
                    <label>发送消息内容</label>
                    <textarea class="form-input" id="editMessage" placeholder="定时发送给 Antigravity 的指令内容..."></textarea>
                </div>
            </div>
            <div class="modal-footer">
                <button class="btn btn-danger" id="btnDelete" onclick="deleteTask()" style="margin-right:auto;display:none">删除</button>
                <button class="btn btn-secondary" onclick="closeModal()">取消</button>
                <button class="btn btn-primary" onclick="saveTask()">保存</button>
            </div>
        </div>
    </div>
    <div class="toast" id="toast"></div>

    <script>
        function formatDuration(seconds) {
            if (seconds < 0 || isNaN(seconds)) return '-';
            if (seconds < 60) return Math.round(seconds) + '秒';
            if (seconds < 3600) return Math.floor(seconds / 60) + '分' + Math.round(seconds % 60) + '秒';
            const h = Math.floor(seconds / 3600);
            const m = Math.floor((seconds % 3600) / 60);
            return h + '小时' + m + '分';
        }

        function formatAge(seconds) {
            if (seconds < 0) return '未知';
            if (seconds < 60) return Math.round(seconds) + '秒前';
            if (seconds < 3600) return Math.floor(seconds / 60) + '分钟前';
            if (seconds < 86400) return Math.floor(seconds / 3600) + '小时前';
            return Math.floor(seconds / 86400) + '天前';
        }

        // Parse log lines to extract recent messages
        function parseRecentMessages(logs) {
            const lines = logs.split('\\n');
            const msgs = [];
            for (let i = lines.length - 1; i >= 0 && msgs.length < 8; i--) {
                const line = lines[i];
                // Match received feishu messages
                const feishuMatch = line.match(/^(\\d{2}:\\d{2}:\\d{2})\\s+📨.*类型:\\s*(\\S+)/);
                if (feishuMatch) {
                    // Look for content line
                    const contentLine = lines[i + 1] || '';
                    const contentMatch = contentLine.match(/内容:\\s*(.+)/);
                    msgs.push({
                        time: feishuMatch[1],
                        type: feishuMatch[2],
                        text: contentMatch ? contentMatch[1].substring(0, 80) : '(消息)',
                        category: 'msg'
                    });
                    continue;
                }
                // Match command execution
                const cmdMatch = line.match(/^(\\d{2}:\\d{2}:\\d{2})\\s+.*执行命令:\\s*\\/(.+)/);
                if (cmdMatch) {
                    msgs.push({ time: cmdMatch[1], type: 'cmd', text: '/' + cmdMatch[2], category: 'cmd' });
                    continue;
                }
                // Match scheduled tasks
                const schedMatch = line.match(/^(\\d{2}:\\d{2}:\\d{2})\\s+.*定时任务触发:\\s*\\[(.+?)\\]/);
                if (schedMatch) {
                    msgs.push({ time: schedMatch[1], type: 'schedule', text: schedMatch[2], category: 'schedule' });
                    continue;
                }
            }
            return msgs.reverse();
        }

        // Calculate next run info for a task
        function getNextRunInfo(task, history) {
            const now = new Date();
            const todayStr = now.toISOString().split('T')[0];
            const [hh, mm] = (task.time || '00:00').split(':').map(Number);
            const taskKey = task.time + '_' + (task.name || task.time);
            const lastRun = history[taskKey] || null;
            const ranToday = lastRun === todayStr;

            // Check weekday constraints
            const dow = now.getDay(); // 0=sunday
            const pyDow = dow === 0 ? 6 : dow - 1; // convert to python: 0=monday

            let runsToday = true;
            if (task.weekday !== undefined && task.weekday !== null) {
                runsToday = (pyDow === task.weekday);
            } else if (task.weekdays && task.weekdays.length > 0) {
                runsToday = task.weekdays.includes(pyDow);
            }
            if (task.monthday !== undefined && task.monthday !== null) {
                runsToday = (now.getDate() === task.monthday);
            }

            const taskTimeToday = new Date(now);
            taskTimeToday.setHours(hh, mm, 0, 0);

            if (runsToday && !ranToday && now < taskTimeToday) {
                const diff = (taskTimeToday - now) / 1000;
                return { status: 'next', label: formatDuration(diff) + '后' };
            }
            if (ranToday) {
                return { status: 'done', label: '今日已执行' };
            }
            if (!runsToday) {
                return { status: 'skip', label: '今日不执行' };
            }
            if (runsToday && now >= taskTimeToday && !ranToday) {
                return { status: 'missed', label: '已错过' };
            }
            return { status: 'skip', label: '-' };
        }

        function getWeekdayLabel(task) {
            const dayNames = ['一','二','三','四','五','六','日'];
            if (task.weekday !== undefined && task.weekday !== null) {
                return '周' + dayNames[task.weekday];
            }
            if (task.weekdays && task.weekdays.length > 0) {
                if (task.weekdays.length === 5 && JSON.stringify(task.weekdays) === '[0,1,2,3,4]') return '工作日';
                return task.weekdays.map(d => '周' + dayNames[d]).join('/');
            }
            if (task.monthday !== undefined) {
                return '每月' + task.monthday + '日';
            }
            return '每天';
        }

        async function fetchStatus() {
            try {
                const res = await fetch('/api/status');
                const data = await res.json();
                const s = data.status || {};
                const sched = data.schedules || [];
                const history = data.schedule_history || {};

                // -- Hostname & Uptime --
                document.getElementById('v-hostname').textContent = s.hostname || '未知';
                if (s.timestamp && s.start_time) {
                    document.getElementById('v-uptime').textContent = '运行 ' + formatDuration(s.timestamp - s.start_time);
                } else {
                    document.getElementById('v-uptime').textContent = '-';
                }

                // -- CDP --
                const cdpEl = document.getElementById('v-cdp');
                const cdpSub = document.getElementById('v-cdp-sub');
                if (s.cdp_connected) {
                    cdpEl.textContent = '已连接 ✅';
                    cdpEl.style.color = '#4ade80';
                    cdpSub.textContent = s.cdp_target || '';
                } else {
                    cdpEl.textContent = '未连接 🔴';
                    cdpEl.style.color = '#f87171';
                    cdpSub.textContent = '等待 CDP 目标...';
                }

                // -- Queue --
                const qSize = s.queue_size != null ? s.queue_size : '-';
                document.getElementById('v-queue').textContent = qSize + ' 个';
                document.getElementById('v-queue-sub').textContent = s.is_processing ? '⚡ 正在处理' : '💤 空闲';

                // -- State --
                const stateEl = document.getElementById('v-state');
                const stateSub = document.getElementById('v-state-sub');
                if (s.restarting) {
                    stateEl.textContent = '重启中 🔄';
                    stateEl.style.color = '#fbbf24';
                    stateSub.textContent = 'Antigravity 重启中...';
                } else if (s.is_processing) {
                    stateEl.textContent = '处理中 ⚡';
                    stateEl.style.color = '#38bdf8';
                    stateSub.textContent = s.current_task || '处理飞书消息';
                } else {
                    stateEl.textContent = '空闲待命 💤';
                    stateEl.style.color = '#94a3b8';
                    stateSub.textContent = '等待新消息';
                }

                // -- Heartbeat --
                const hbEl = document.getElementById('v-heartbeat');
                const hbSub = document.getElementById('v-heartbeat-sub');
                if (data.heartbeat_age != null) {
                    const age = data.heartbeat_age;
                    if (age < 120) {
                        hbEl.textContent = '正常 💚';
                        hbEl.style.color = '#4ade80';
                    } else if (age < 300) {
                        hbEl.textContent = '延迟 💛';
                        hbEl.style.color = '#fbbf24';
                    } else {
                        hbEl.textContent = '超时 🔴';
                        hbEl.style.color = '#f87171';
                    }
                    hbSub.textContent = formatAge(age);
                } else {
                    hbEl.textContent = '无数据';
                    hbEl.style.color = '#64748b';
                    hbSub.textContent = '心跳文件不存在';
                }

                // -- Connection badge --
                const badge = document.getElementById('connection-badge');
                if (s.feishu_ws_healthy && s.cdp_connected) {
                    badge.innerHTML = '<div class="pulse-dot green"><div class="ring"></div><div class="core"></div></div><span style="color:#4ade80">全部正常</span>';
                } else if (s.cdp_connected || s.feishu_ws_conn_alive) {
                    badge.innerHTML = '<div class="pulse-dot amber"><div class="ring"></div><div class="core"></div></div><span style="color:#fbbf24">部分异常</span>';
                } else if (s.hostname) {
                    badge.innerHTML = '<div class="pulse-dot amber"><div class="ring"></div><div class="core"></div></div><span style="color:#fbbf24">服务运行中</span>';
                } else {
                    badge.innerHTML = '<div class="pulse-dot red"><div class="ring"></div><div class="core"></div></div><span style="color:#f87171">等待数据</span>';
                }

                // -- Update time --
                document.getElementById('v-time').textContent = s.time_str || new Date().toLocaleTimeString();

                // -- Auto Accept --
                const aa = data.auto_accept || {};
                const aaStatus = document.getElementById('v-aa-status');
                const aaSub = document.getElementById('v-aa-sub');
                const aaBadge = document.getElementById('v-aa-badge');
                const aaCdp = document.getElementById('v-aa-cdp');
                const aaClicks = document.getElementById('v-aa-clicks');
                const aaCycles = document.getElementById('v-aa-cycles');
                const aaUptime = document.getElementById('v-aa-uptime');
                const aaHistory = document.getElementById('v-aa-history');

                if (aa.running) {
                    const aaStats = aa.stats || {};
                    const actionCount = aaStats.action_clicks || 0;
                    const expandCount = aaStats.expand_clicks || 0;
                    const dropdownCount = aaStats.dropdown_clicks || 0;
                    aaStatus.textContent = '运行中 ✅';
                    aaStatus.style.color = '#4ade80';
                    aaSub.textContent = '✅ ' + actionCount + ' 同意' + (expandCount > 0 ? ' | 📂 ' + expandCount + ' 展开' : '');
                    aaBadge.textContent = '运行中';
                    aaBadge.style.background = 'rgba(74,222,128,0.15)'; aaBadge.style.color = '#4ade80';
                    aaCdp.textContent = aa.cdp_connected ? '🟢 端口 ' + (aa.cdp_port || '?') : '🔴 断开';
                    aaCdp.style.color = aa.cdp_connected ? '#4ade80' : '#f87171';
                    aaClicks.textContent = actionCount;
                    aaClicks.style.color = actionCount > 0 ? '#4ade80' : '#e2e8f0';
                    aaCycles.textContent = aaStats.cycles || 0;
                    aaUptime.textContent = formatDuration(aa.uptime || 0);
                    const clicks = aa.recent_clicks || [];
                    // 只显示 action 类型，expand 静默不显示
                    const actionClicks = clicks.filter(c => c.type === 'action' || c.type === 'dropdown');
                    if (actionClicks.length > 0) {
                        aaHistory.innerHTML = actionClicks.slice().reverse().map(c => {
                            const icon = c.type === 'action' ? '✅' : c.type === 'dropdown' ? '📋' : '📂';
                            const color = c.type === 'action' ? '#4ade80' : c.type === 'dropdown' ? '#a78bfa' : '#64748b';
                            return '<div style="padding:2px 0;border-bottom:1px solid rgba(255,255,255,0.03)">' +
                                '<span style="color:#64748b">' + c.time + '</span> ' +
                                '<span>' + icon + '</span> ' +
                                '<span style="color:' + color + '">' + escapeHtml(c.text) + '</span></div>';
                        }).join('');
                    } else {
                        aaHistory.innerHTML = '<span style="color:#475569">暂无同意操作</span>';
                    }
                } else if (aa.timestamp) {
                    aaStatus.textContent = '已停止 ⚠️';
                    aaStatus.style.color = '#fbbf24';
                    aaSub.textContent = '进程未运行';
                    aaBadge.textContent = '停止';
                    aaBadge.style.background = 'rgba(251,191,36,0.15)'; aaBadge.style.color = '#fbbf24';
                } else {
                    aaStatus.textContent = '未启动';
                    aaStatus.style.color = '#64748b';
                    aaSub.textContent = '-';
                    aaBadge.textContent = '离线';
                }

                // -- WebSocket detail --
                const wsConn = document.getElementById('v-ws-conn');
                const wsHealth = document.getElementById('v-ws-health');
                const wsLastEvt = document.getElementById('v-ws-last-event');
                const wsDead = document.getElementById('v-ws-dead');
                const wsBadge = document.getElementById('v-ws-badge');

                if (s.feishu_ws_conn_alive === true) {
                    wsConn.textContent = '🟢 已连接'; wsConn.style.color = '#4ade80';
                } else if (s.feishu_ws_conn_alive === false) {
                    wsConn.textContent = '🔴 断开'; wsConn.style.color = '#f87171';
                } else {
                    wsConn.textContent = '❓ 未知'; wsConn.style.color = '#64748b';
                }

                if (s.feishu_ws_healthy === true) {
                    wsHealth.textContent = '✅ 健康'; wsHealth.style.color = '#4ade80';
                    wsBadge.textContent = '健康';
                    wsBadge.style.background = 'rgba(74,222,128,0.15)'; wsBadge.style.color = '#4ade80';
                } else if (s.feishu_ws_healthy === false) {
                    wsHealth.textContent = '⚠️ 异常'; wsHealth.style.color = '#fbbf24';
                    wsBadge.textContent = '异常';
                    wsBadge.style.background = 'rgba(251,191,36,0.15)'; wsBadge.style.color = '#fbbf24';
                } else {
                    wsHealth.textContent = '-'; wsHealth.style.color = '#64748b';
                    wsBadge.textContent = '未知';
                }

                if (s.feishu_ws_last_event_age >= 0) {
                    wsLastEvt.textContent = formatAge(s.feishu_ws_last_event_age);
                    wsLastEvt.style.color = s.feishu_ws_last_event_age < 600 ? '#e2e8f0' : '#fbbf24';
                } else {
                    wsLastEvt.textContent = '-';
                }

                if (s.feishu_ws_dead_since > 0) {
                    wsDead.textContent = '⚠️ ' + formatDuration(s.feishu_ws_dead_since);
                    wsDead.style.color = '#f87171';
                } else {
                    wsDead.textContent = '✅ 正常';
                    wsDead.style.color = '#4ade80';
                }

                // -- Recent messages from logs --
                const msgs = parseRecentMessages(data.logs || '');
                const msgContainer = document.getElementById('v-messages');
                document.getElementById('v-msg-count').textContent = msgs.length;
                if (msgs.length === 0) {
                    msgContainer.innerHTML = '<div style="color:#475569;font-size:12px;padding:8px 0">暂无最近消息</div>';
                } else {
                    msgContainer.innerHTML = msgs.map(m => {
                        const catClass = m.category === 'cmd' ? 'cmd' : m.category === 'schedule' ? 'schedule' : 'msg';
                        const catLabel = m.category === 'cmd' ? '命令' : m.category === 'schedule' ? '定时' : '消息';
                        return '<div class="msg-item"><div style="display:flex;align-items:center">' +
                            '<span class="msg-time">' + m.time + '</span>' +
                            '<span class="msg-type ' + catClass + '">' + catLabel + '</span></div>' +
                            '<div class="msg-text">' + escapeHtml(m.text) + '</div></div>';
                    }).join('');
                }

                // -- Logs --
                const logEl = document.getElementById('v-logs');
                const isScrolledToBottom = logEl.scrollHeight - logEl.clientHeight <= logEl.scrollTop + 50;
                logEl.textContent = data.logs;
                const logLines = (data.logs || '').split('\\n').length;
                document.getElementById('v-log-lines').textContent = logLines + ' 行';
                if (isScrolledToBottom) logEl.scrollTop = logEl.scrollHeight;

                // -- Scheduled tasks --
                const schedEl = document.getElementById('v-schedules');
                const enabledCount = sched.filter(t => t.enabled !== false).length;
                document.getElementById('v-task-count').textContent = enabledCount + '/' + sched.length + ' 启用';
                // Store for modal editing
                window._schedTasks = sched;

                if (sched.length === 0) {
                    schedEl.innerHTML = '<div style="color:#475569;font-size:13px">无定时任务</div>';
                } else {
                    schedEl.innerHTML = sched.map((t, i) => {
                        const enabled = t.enabled !== false;
                        const nextInfo = getNextRunInfo(t, history);
                        const weekLabel = getWeekdayLabel(t);
                        let nextTag = '';
                        if (enabled) {
                            if (nextInfo.status === 'done') nextTag = '<span class="tag done">✅ ' + nextInfo.label + '</span>';
                            else if (nextInfo.status === 'next') nextTag = '<span class="tag next">⏳ ' + nextInfo.label + '</span>';
                            else if (nextInfo.status === 'missed') nextTag = '<span class="tag missed">⚠️ ' + nextInfo.label + '</span>';
                            else nextTag = '<span style="color:#64748b;font-size:10px">' + nextInfo.label + '</span>';
                        }
                        return '<div class="schedule-item" onclick="openEditTask(' + i + ')">' +
                            '<div class="schedule-top">' +
                            '<span class="schedule-name">' + escapeHtml(t.name || '任务' + (i+1)) + '</span>' +
                            '<div class="schedule-actions">' +
                            '<span class="schedule-time" style="margin-right:8px">' + t.time + '</span>' +
                            '<label class="toggle" onclick="event.stopPropagation()">' +
                            '<input type="checkbox"' + (enabled ? ' checked' : '') + ' onchange="toggleTask(' + i + ',this.checked)">' +
                            '<span class="slider"></span></label>' +
                            '</div></div>' +
                            '<div class="schedule-meta">' +
                            '<span class="tag weekday">' + weekLabel + '</span>' +
                            nextTag + '</div></div>';
                    }).join('');
                }

            } catch(e) {
                console.error('Fetch error:', e);
            }
        }

        function escapeHtml(str) {
            const d = document.createElement('div');
            d.textContent = str;
            return d.innerHTML;
        }

        // ===== Task editing logic =====
        const dayNames = ['一','二','三','四','五','六','日'];

        function showToast(msg, type) {
            const t = document.getElementById('toast');
            t.textContent = msg;
            t.className = 'toast ' + type + ' show';
            setTimeout(() => t.classList.remove('show'), 2500);
        }

        function onFreqChange() {
            const v = document.getElementById('editFreq').value;
            document.getElementById('weekdayPickerGroup').style.display = (v === 'weekday') ? '' : 'none';
            document.getElementById('monthdayGroup').style.display = (v === 'monthday') ? '' : 'none';
        }

        function buildWeekdayPicker(selected) {
            const container = document.getElementById('weekdayPicker');
            container.innerHTML = '';
            for (let i = 0; i < 7; i++) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'weekday-btn' + (selected.includes(i) ? ' active' : '');
                btn.textContent = '周' + dayNames[i];
                btn.dataset.day = i;
                btn.onclick = function() { this.classList.toggle('active'); };
                container.appendChild(btn);
            }
        }

        function getSelectedWeekdays() {
            return Array.from(document.querySelectorAll('#weekdayPicker .weekday-btn.active')).map(b => parseInt(b.dataset.day));
        }

        function openAddTask() {
            document.getElementById('modalTitle').textContent = '添加定时任务';
            document.getElementById('editIndex').value = '-1';
            document.getElementById('editName').value = '';
            document.getElementById('editTime').value = '09:00';
            document.getElementById('editFreq').value = 'daily';
            document.getElementById('editMessage').value = '';
            document.getElementById('editMonthday').value = '1';
            document.getElementById('btnDelete').style.display = 'none';
            buildWeekdayPicker([]);
            onFreqChange();
            document.getElementById('taskModal').classList.add('show');
        }

        function openEditTask(idx) {
            const t = window._schedTasks[idx];
            if (!t) return;
            document.getElementById('modalTitle').textContent = '编辑定时任务';
            document.getElementById('editIndex').value = idx;
            document.getElementById('editName').value = t.name || '';
            document.getElementById('editTime').value = t.time || '09:00';
            document.getElementById('editMessage').value = t.message || '';
            document.getElementById('btnDelete').style.display = '';

            // Determine freq type
            let freq = 'daily';
            let selectedDays = [];
            if (t.weekday !== undefined && t.weekday !== null) {
                freq = 'weekday';
                selectedDays = [t.weekday];
            } else if (t.weekdays && t.weekdays.length > 0) {
                if (t.weekdays.length === 5 && JSON.stringify(t.weekdays) === '[0,1,2,3,4]') {
                    freq = 'weekdays';
                } else {
                    freq = 'weekday';
                    selectedDays = t.weekdays;
                }
            } else if (t.monthday !== undefined) {
                freq = 'monthday';
                document.getElementById('editMonthday').value = t.monthday;
            }
            document.getElementById('editFreq').value = freq;
            buildWeekdayPicker(selectedDays);
            onFreqChange();
            document.getElementById('taskModal').classList.add('show');
        }

        function closeModal() {
            document.getElementById('taskModal').classList.remove('show');
        }

        // Close modal on overlay click
        document.getElementById('taskModal').addEventListener('click', function(e) {
            if (e.target === this) closeModal();
        });

        async function saveTask() {
            const idx = parseInt(document.getElementById('editIndex').value);
            const name = document.getElementById('editName').value.trim();
            const time = document.getElementById('editTime').value;
            const message = document.getElementById('editMessage').value.trim();
            const freq = document.getElementById('editFreq').value;

            if (!name) { showToast('请填写任务名称', 'error'); return; }
            if (!time) { showToast('请设置执行时间', 'error'); return; }
            if (!message) { showToast('请填写消息内容', 'error'); return; }

            const task = { name, time, message, enabled: true };

            // Inherit enabled status when editing
            if (idx >= 0 && window._schedTasks[idx]) {
                task.enabled = window._schedTasks[idx].enabled !== false;
            }

            if (freq === 'weekdays') {
                task.weekdays = [0,1,2,3,4];
            } else if (freq === 'weekday') {
                const days = getSelectedWeekdays();
                if (days.length === 0) { showToast('请至少选择一天', 'error'); return; }
                if (days.length === 1) {
                    task.weekday = days[0];
                } else {
                    task.weekdays = days.sort();
                }
            } else if (freq === 'monthday') {
                const md = parseInt(document.getElementById('editMonthday').value);
                if (isNaN(md) || md < 1 || md > 31) { showToast('日期需在 1-31 之间', 'error'); return; }
                task.monthday = md;
            }
            // freq === 'daily' -> no extra field

            try {
                const res = await fetch('/api/scheduled_tasks', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ action: 'save', index: idx, task: task })
                });
                const result = await res.json();
                if (result.ok) {
                    showToast('✅ 已保存', 'success');
                    closeModal();
                    fetchStatus();
                } else {
                    showToast('保存失败: ' + (result.error || ''), 'error');
                }
            } catch(e) {
                showToast('网络错误', 'error');
            }
        }

        async function deleteTask() {
            const idx = parseInt(document.getElementById('editIndex').value);
            if (idx < 0) return;
            const t = window._schedTasks[idx];
            if (!confirm('确定删除「' + (t.name || '任务') + '」？')) return;
            try {
                const res = await fetch('/api/scheduled_tasks', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ action: 'delete', index: idx })
                });
                const result = await res.json();
                if (result.ok) {
                    showToast('🗑️ 已删除', 'success');
                    closeModal();
                    fetchStatus();
                } else {
                    showToast('删除失败', 'error');
                }
            } catch(e) {
                showToast('网络错误', 'error');
            }
        }

        async function toggleTask(idx, enabled) {
            try {
                await fetch('/api/scheduled_tasks', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ action: 'toggle', index: idx, enabled: enabled })
                });
            } catch(e) { /* silent */ }
        }

        fetchStatus();
        setInterval(fetchStatus, 3000);
    </script>
</body>
</html>
"""

def read_tail_logs(filepath, lines=100):
    if not os.path.exists(filepath):
        return "Log file not found."
    try:
        with open(filepath, 'rb') as f:
            f.seek(0, 2)
            end_pos = f.tell()
            block_size = min(end_pos, 96 * 1024)  # read last 96KB max
            f.seek(max(0, end_pos - block_size), 0)
            data = f.read()
            lines_list = data.decode('utf-8', errors='replace').splitlines()
            return '\n'.join(lines_list[-lines:])
    except Exception as e:
        return f"Error reading logs: {e}"

import re as _re
import socket as _socket

def infer_status_from_logs(logs_text, existing=None):
    """Parse debug.log tail to infer service status when status.json is unavailable."""
    s = dict(existing or {})
    s.setdefault('hostname', _socket.gethostname())
    s.setdefault('time_str', time.strftime('%Y-%m-%d %H:%M:%S'))
    s.setdefault('timestamp', time.time())

    # CDP connected?
    cdp_ok = False
    if 'CDP 连接成功' in logs_text or 'CDP 自动重连成功' in logs_text or 'CDP 重连成功' in logs_text:
        cdp_ok = True
    if 'CDP 连接失败' in logs_text or 'CDP 断开' in logs_text or 'WebSocket reader 异常' in logs_text:
        last_ok = max(logs_text.rfind('CDP 连接成功'), logs_text.rfind('CDP 自动重连成功'), logs_text.rfind('CDP 重连成功'))
        last_fail = max(logs_text.rfind('CDP 连接失败'), logs_text.rfind('CDP 断开'), logs_text.rfind('WebSocket reader 异常'))
        cdp_ok = last_ok > last_fail
    s['cdp_connected'] = cdp_ok

    # Feishu connected?
    s['feishu_connected'] = 'connected to wss://' in logs_text

    # Processing?
    s.setdefault('is_processing', False)
    s.setdefault('restarting', False)
    s.setdefault('queue_size', 0)

    return s


def load_scheduled_tasks():
    """Load scheduled tasks from JSON file."""
    if os.path.exists(SCHEDULED_TASKS_FILE):
        try:
            with open(SCHEDULED_TASKS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return []


def save_scheduled_tasks(tasks):
    """Save scheduled tasks to JSON file."""
    with open(SCHEDULED_TASKS_FILE, 'w', encoding='utf-8') as f:
        json.dump(tasks, f, ensure_ascii=False, indent=2)
        f.write('\n')


def load_schedule_history():
    """Load scheduled task execution history."""
    if os.path.exists(SCHEDULED_HISTORY_FILE):
        try:
            with open(SCHEDULED_HISTORY_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def load_auto_accept_status():
    """读取自动同意状态文件"""
    if os.path.exists(AUTO_ACCEPT_STATUS_FILE):
        try:
            with open(AUTO_ACCEPT_STATUS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            # 检查是否过期（30秒未更新则认为停止）
            if time.time() - data.get('timestamp', 0) > 30:
                data['running'] = False
            return data
        except Exception:
            pass
    return {}


def get_heartbeat_age():
    """Get age in seconds of the heartbeat file, or None if not exists."""
    if os.path.exists(HEARTBEAT_FILE):
        try:
            mtime = os.path.getmtime(HEARTBEAT_FILE)
            return time.time() - mtime
        except Exception:
            pass
    return None


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/':
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(HTML_TEMPLATE.encode('utf-8'))
        elif self.path == '/api/status':
            status_data = {}
            if os.path.exists(STATUS_FILE):
                try:
                    with open(STATUS_FILE, 'r', encoding='utf-8') as f:
                        status_data = json.load(f)
                except Exception:
                    pass

            logs = read_tail_logs(LOG_FILE, lines=150)

            # Fallback: infer status from logs if status.json is empty/stale
            if not status_data or not status_data.get('hostname'):
                status_data = infer_status_from_logs(logs, status_data)

            # Enrich with feishu_connected for badge
            if 'feishu_connected' not in status_data:
                status_data['feishu_connected'] = status_data.get('feishu_ws_conn_alive', False)

            response = {
                "status": status_data,
                "logs": logs,
                "schedules": load_scheduled_tasks(),
                "schedule_history": load_schedule_history(),
                "heartbeat_age": get_heartbeat_age(),
                "auto_accept": load_auto_accept_status(),
            }
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps(response, ensure_ascii=False).encode('utf-8'))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == '/api/scheduled_tasks':
            try:
                length = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                action = body.get('action')
                tasks = load_scheduled_tasks()

                if action == 'save':
                    idx = body.get('index', -1)
                    task = body.get('task', {})
                    if idx >= 0 and idx < len(tasks):
                        tasks[idx] = task
                    else:
                        tasks.append(task)

                elif action == 'delete':
                    idx = body.get('index', -1)
                    if 0 <= idx < len(tasks):
                        tasks.pop(idx)
                    else:
                        self._json_response({'ok': False, 'error': 'Invalid index'})
                        return

                elif action == 'toggle':
                    idx = body.get('index', -1)
                    enabled = body.get('enabled', True)
                    if 0 <= idx < len(tasks):
                        tasks[idx]['enabled'] = enabled
                    else:
                        self._json_response({'ok': False, 'error': 'Invalid index'})
                        return

                else:
                    self._json_response({'ok': False, 'error': 'Unknown action'})
                    return

                save_scheduled_tasks(tasks)
                self._json_response({'ok': True})
            except Exception as e:
                self._json_response({'ok': False, 'error': str(e)})
        else:
            self.send_response(404)
            self.end_headers()

    def _json_response(self, data, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def log_message(self, format, *args):
        # Disable default logging to keep console clean
        pass

def main():
    server_address = ('0.0.0.0', PORT)
    httpd = ThreadingHTTPServer(server_address, DashboardHandler)
    print(f"🚀 飞书远控状态大屏已启动！")
    print(f"👉 请在浏览器访问 http://127.0.0.1:{PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 状态大屏已关闭")

if __name__ == '__main__':
    main()
