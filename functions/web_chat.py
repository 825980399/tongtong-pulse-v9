"""web_chat —— Web对话窗口 · 独立HTTP服务

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日
"""

import json
import os
import re
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nucleus._silent_except import silent_exc
from nucleus.const import ChatEvent, EyeEvent
from nucleus.truth_foundation import (
    m49482_presence_payload,
    m49482_skip_test_presence,
    m49482_web_user_name,
)

FUNCTION_META = {
    "name": "Web对话窗口",
    "class_name": "WebChatServer",
    "always_on": True,
    "thread_mode": "background",
}

# 内存中的回复队列（★FIX: 限制上限，避免无客户端轮询时内存无限增长）
_reply_queue: deque = deque(maxlen=200)
_reply_lock = threading.Lock()
_reply_seq = 0          # ★480 刀17：单调递增游标

# ★493.420 A158：Web 消息 ID / 元数据
_m420_msg_seq = 0
_m420_msg_lock = threading.Lock()
_M420_ROLE_DISPLAY = {"owner": "小林", "star": "星轨", "lamp": "路灯", "guest": "访客"}
_M420_TEST_ROLE_DISPLAY = {"owner": "测试", "star": "星轨", "lamp": "路灯", "guest": "访客"}


def _m420_new_message_id() -> str:
    global _m420_msg_seq
    with _m420_msg_lock:
        _m420_msg_seq += 1
        _seq = _m420_msg_seq
    return f"ctx:web:{int(time.time() * 1000)}:{_seq}"[:64]


def _m420_clean_text(value, limit: int) -> str:
    if isinstance(value, str):
        return value.strip()[:limit]
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)[:limit]
    return ""


def _m420_is_loopback_addr(addr) -> bool:
    try:
        _ip = str((addr or ("",))[0] or "").strip()
    except Exception as _e:
        silent_exc(_e, where="functions.web_chat::_m420_is_loopback_addr", level="debug")
        return False
    return _ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def _m420_safe_print(msg: str) -> None:
    try:
        print(msg)
    except Exception as _e:
        silent_exc(_e, where="functions.web_chat::_m420_safe_print.stdout", level="debug")
        try:
            import sys as _sys
            _sys.stdout.write(str(msg) + "\n")
        except Exception as _e2:
            silent_exc(_e2, where="functions.web_chat::_m420_safe_print.fallback", level="debug")


def _m420_print_input(user_name: str, actor_role: str, session_id: str,
                      message_id: str, is_test: bool, text: str) -> None:
    """★493.420 A158：非空输入打印到服务进程控制台（安全 stdout + logger 各一条）。"""
    _t = str(text or "")
    if not _t:
        return
    try:
        _m420_safe_print(f"💬 {user_name}: {_t[:300]}")
    except Exception as _e:
        silent_exc(_e, where="functions.web_chat::_m420_print_input.stdout", level="debug")
    try:
        _m480_lg().info(
            "[493.420][Web输入] actor=%s session=%s msg_id=%s is_test=%s: %s",
            str(actor_role or "owner"), str(session_id or ""), str(message_id or ""),
            bool(is_test), _t[:300])
    except Exception as _e2:
        silent_exc(_e2, where="functions.web_chat::_m420_print_input.logger", level="debug")


def push_reply(content: str, source: str = "", correlation_id: str | None = None,
               is_test: bool = False, session_id: str = "", channel: str = "reply",
               source_organ: str = ""):
    # ★493.467 A192-2：Web 队列只收 Web/内部回复；企微来源（cid/session 带 wecom:
    #   前缀或 source/source_organ 明确企微）一律丢弃，防 Web 与企微互相串台。
    _cid_k = str(correlation_id or "").strip().lower()
    _sid_k = str(session_id or "").strip().lower()
    _src_k = str(source or "").strip().lower()
    _organ_k = str(source_organ or "").strip().lower()
    _m49471_gate = False
    try:
        import config as _c49471wc
        _m49471_gate = bool(getattr(_c49471wc, "M49471_STATE_AUDIT_FIX", False))
    except Exception as _e49471wc:  # noqa: BLE001
        from nucleus._silent_except import silent_exc as _se49471wc
        _se49471wc(_e49471wc, where="web_chat.push_reply.m49471_gate", level="debug")
        _m49471_gate = False
    if (_cid_k.startswith("wecom:") or _sid_k.startswith("wecom:")
            or _src_k.startswith("wecom")
            or _organ_k in ("wecom", "企业微信", "企业微信桥接器", "wecom_chat_bridge")):
        return False if _m49471_gate else None
    global _reply_seq
    with _reply_lock:
        _reply_seq += 1
        _reply_to = None
        if correlation_id is not None and str(correlation_id).strip():
            _reply_to = str(correlation_id).strip()[:64]
        # ★493.458 N6：队列项带 channel（默认 reply；主动消息 proactive），旧调用/旧前端兼容
        _channel = str(channel or "reply").strip()[:20] or "reply"
        if _channel == "reply" and str(source or "").startswith("initiative_"):
            _channel = "proactive"
        if _channel == "proactive":
            _reply_to = None
        _reply_queue.append({
            "content": content,
            "source": source,
            "timestamp": time.time(),
            "seq": _reply_seq,
            "role": "assistant",
            "reply_to": _reply_to,
            "session_id": str(session_id or "")[:80],
            "is_test": bool(is_test),
            "channel": _channel,
        })
    return True if _m49471_gate else None


def push_user_message(content: str, user_name: str = "", actor_role: str = "owner",
                      session_id: str = "", message_id: str = "",
                      client_msg_id: str = "", source: str = "web_chat"):
    """★493.420 A158：Page 回显后台注入的用户消息（role=user；先用户后回复）。"""
    global _reply_seq
    with _reply_lock:
        _reply_seq += 1
        _role = str(actor_role or "owner")[:32]
        _uname = str(user_name or _M420_ROLE_DISPLAY.get(_role, "你"))[:40]
        _item = {
            "role": "user",
            "content": str(content or ""),
            "actor_role": _role,
            "user_name": _uname,
            "session_id": str(session_id or "")[:80],
            "message_id": str(message_id or "")[:64],
            "client_msg_id": str(client_msg_id or "")[:80],
            "source": str(source or "web_chat")[:40],
            "timestamp": time.time(),
            "seq": _reply_seq,
        }
        _reply_queue.append(_item)
        return _item


def pop_replies(since_id=None):
    """★480 刀17（台账 C12 裁决）：可选游标读取，修跨渠道回复串台。

    不传 since_id（或开关关）⇒ **逐字保持旧行为**：全取并清空。
    传整数 ⇒ 只返回 seq 更大的、**不清空** ⇒ 多个客户端各维护自己的游标，
    互不会把对方的回复取走。不改前端协议，老客户端零感知。
    """
    with _reply_lock:
        if since_id is None or not _m480_cfg("ENABLE_M480_REPLY_CURSOR", True):
            replies = list(_reply_queue)
            _reply_queue.clear()
        else:
            replies = [r for r in _reply_queue
                       if isinstance(r, dict) and int(r.get("seq") or 0) > since_id]
    return replies

# 上传文件保存目录
_UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uploads")


# ============ ★480：S 系列四项的开关与判据 ============
def _m480_cfg(name: str, default):
    """读 config（读不到就用缺省；`None` 视作缺省，与铁律同向）。"""
    import sys as _sys
    _c = _sys.modules.get("config")
    if _c is None:
        return default
    _v = getattr(_c, name, default)
    return default if _v is None else _v


def _m480_lg():
    """★480：本模块此前**没有 logger**，只有 silent_exc。
    路径沙箱的拒写必须留痕（否则"为什么这个文件没被 OCR"无从回答），
    但又不能因 logger 不可用而打断主流程 ⇒ 退化到标准库 logger。"""
    try:
        from nucleus.logger import get_module_logger
        return get_module_logger("Web对话")
    except Exception as _e:
        silent_exc(_e, where="functions.web_chat::_m480_lg", level="debug")
        import logging
        _std = logging.getLogger("web_chat")
        _std.debug("get_module_logger 不可用: %s", type(_e).__name__)
        return _std


def _m480_guard_replies_on() -> bool:
    """★480 刀8：`/replies` 是否做同源校验（缺省 True）。"""
    _v = _m480_cfg("WEB_CHAT_GUARD_REPLIES", True)
    if isinstance(_v, str):
        return _v.strip().lower() in ("1", "true", "yes", "on")
    return bool(_v)


def _m480_max_upload_bytes() -> int:
    """★480 刀10：上传大小上限（字节）。<=0 ⇒ 不限制（逐字回到旧行为）。"""
    try:
        return int(_m480_cfg("WEB_CHAT_MAX_UPLOAD_BYTES", 32 * 1024 * 1024))
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="functions.web_chat::_m480_max_upload_bytes",
                   level="debug")
        return 32 * 1024 * 1024


def _parse_content_length(raw) -> int | None:
    """★493.491 P1-05：严格解析 Content-Length。

    缺失（None）/空串按 0 兼容旧行为；去空白后必须是纯 ASCII 十进制数字；
    负数、正负号、小数、非 ASCII 数字或任意非数字一律返回 None（非法）。
    """
    if raw is None:
        return 0
    try:
        _s = str(raw).strip()
    except Exception as _e:
        silent_exc(_e, where="functions.web_chat::_parse_content_length",
                   level="debug")
        return None
    if _s == "":
        return 0
    if not _s.isascii() or not _s.isdigit():
        return None
    try:
        return int(_s, 10)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="functions.web_chat::_parse_content_length.int",
                   level="debug")
        return None


def _m491_parse_host_header(host) -> str | None:
    """★493.491 P1-02：严格解析 Host 头 → 归一化小写 hostname；畸形返回 None。"""
    try:
        from urllib.parse import urlsplit as _us
        _p = _us("//" + str(host or "").strip())
        _port = _p.port
    except (ValueError, UnicodeError) as _e:
        silent_exc(_e, where="functions.web_chat::_m491_parse_host_header",
                   level="debug")
        return None
    if (_p.username is not None or _p.password is not None
            or _p.path or _p.query or _p.fragment or not _p.hostname):
        return None
    if _port is not None and not (0 <= _port <= 65535):
        return None
    return _p.hostname.lower()


def _m491_parse_origin_host(origin) -> str | None:
    """★493.491 P1-02：严格解析 Origin 头 → 归一化小写 hostname；畸形返回 None。"""
    try:
        from urllib.parse import urlsplit as _us
        _p = _us(str(origin or "").strip())
        _port = _p.port
    except (ValueError, UnicodeError) as _e:
        silent_exc(_e, where="functions.web_chat::_m491_parse_origin_host",
                   level="debug")
        return None
    if _p.scheme.lower() not in ("http", "https"):
        return None
    if (_p.username is not None or _p.password is not None
            or _p.path not in ("", "/") or _p.query or _p.fragment
            or not _p.hostname):
        return None
    if _port is not None and not (0 <= _port <= 65535):
        return None
    return _p.hostname.lower()


# ★493.466 A189-3：上传文件名清洗（白名单字符 + 保留最终扩展名 + 禁保留设备名/尾随点空格/..）
_M49466_RESERVED_NAMES = frozenset((
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
))


def _m49466_sanitize_upload_name(filename: str) -> str | None:
    """把任意客户端文件名收敛为安全 ASCII 文件名；非法/空返回 None。

    - 只保留最终末段（去目录/防路径穿越）；
    - 白名单 `[A-Za-z0-9._-]`，其余替换为 `_`；
    - 保留最终扩展名（仅字母数字）；
    - 去首尾点/空格，禁止 Windows 保留设备名（加上前导 `_` 而非放行）；
    - 去除控制字符。
    """
    _raw = str(filename or "").replace("\\", "/")
    _base = _raw.rsplit("/", 1)[-1]
    _base = "".join(_ch for _ch in _base if ord(_ch) >= 32 and ord(_ch) != 127).strip()
    if not _base or _base in (".", ".."):
        return None
    _base = _base.rstrip(" .")
    if not _base:
        return None
    if "." in _base:
        _stem, _ext = _base.rsplit(".", 1)
        _ext = re.sub(r"[^A-Za-z0-9]", "", _ext)
    else:
        _stem, _ext = _base, ""
    _stem = _stem.rstrip(" .")
    _stem = re.sub(r"[^A-Za-z0-9._-]", "_", _stem)
    _stem = re.sub(r"_{2,}", "_", _stem).strip("._-")
    if not _stem:
        _stem = "upload_file"
    if _stem.upper() in _M49466_RESERVED_NAMES:
        _stem = "_" + _stem
    return f"{_stem}.{_ext}" if _ext else _stem


def _m480_path_under_uploads(path: str) -> tuple:
    """★480 刀7：路径必须落在 `data/uploads/` 之下（按**路径语义**判，不按字符串前缀）。

    为什么不用 `str.startswith`：`data/uploads_evil/x.jpg` 会被前缀判据放行。
    """
    import os as _os
    try:
        _root = _os.path.abspath(_UPLOAD_DIR)
        _p = _os.path.abspath(str(path))
        _rel = _os.path.relpath(_p, _root)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="functions.web_chat::_m480_path_under_uploads",
                   level="debug")
        return False, f"路径解析失败: {type(_e).__name__}"
    if _rel == _os.pardir or _rel.startswith(_os.pardir + _os.sep):
        return False, "不在 data/uploads 之下"
    return True, ""

# HTML页面
WEB_CHAT_HTML = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>💬 曈曈 · 对话窗口</title>
<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { 
    background: #0a0a0f; color: #e0e0e0; 
    font-family: 'Microsoft YaHei', 'PingFang SC', sans-serif;
    height: 100vh; display: flex; flex-direction: column;
}
.header { 
    background: #111122; padding: 12px 20px;
    border-bottom: 1px solid #1a1a2e;
    display: flex; align-items: center; gap: 10px;
}
.header h1 { font-size: 1.2em; color: #00d4ff; }
.header .status { font-size: 0.8em; color: #00ff88; }
.chat-area {
    flex: 1; overflow-y: auto; padding: 20px;
    display: flex; flex-direction: column; gap: 12px;
}
.message { max-width: 80%; padding: 10px 15px; border-radius: 12px; line-height: 1.6; }
.message.user { align-self: flex-end; background: #1a3a5c; color: #e0e0e0; }
.message.bot { align-self: flex-start; background: #111122; border: 1px solid #1a1a2e; }
.message .sender { font-size: 0.75em; color: #888; margin-bottom: 4px; }
.message pre { 
    background: #0a0a0f; padding: 10px; border-radius: 8px;
    overflow-x: auto; font-family: 'Consolas', monospace; font-size: 0.9em;
    margin: 5px 0;
}
.message img { max-width: 200px; border-radius: 8px; margin: 5px 0; cursor: pointer; }
.input-area {
    background: #111122; padding: 15px 20px;
    border-top: 1px solid #1a1a2e;
}
.input-area textarea {
    width: 100%; background: #0a0a0f; color: #e0e0e0;
    border: 1px solid #1a1a2e; border-radius: 8px;
    padding: 10px; font-family: inherit; font-size: 0.95em;
    resize: vertical; min-height: 60px; max-height: 200px;
}
.input-area textarea:focus { outline: none; border-color: #00d4ff; }
.input-area .buttons {
    display: flex; justify-content: space-between; align-items: center; margin-top: 8px;
}
.input-area .buttons-left { display: flex; gap: 8px; align-items: center; }
.input-area .buttons-right { display: flex; gap: 10px; }
.input-area button {
    padding: 8px 20px; border: none; border-radius: 6px;
    cursor: pointer; font-size: 0.9em; transition: background 0.2s;
}
.btn-send { background: #00d4ff; color: #0a0a0f; }
.btn-send:hover { background: #00b8e0; }
.btn-clear { background: #1a1a2e; color: #888; }
.btn-clear:hover { background: #2a2a3e; }
.btn-upload { 
    background: #1a1a2e; color: #00d4ff; border: 1px solid #00d4ff;
    padding: 8px 15px; border-radius: 6px; cursor: pointer; font-size: 0.9em;
    transition: all 0.2s;
}
.btn-upload:hover { background: #00d4ff20; }
#fileInfo { font-size: 0.8em; color: #888; margin-left: 8px; }
.thinking { color: #ffaa00; font-style: italic; padding: 10px; }
#dropZone {
    display: none; position: absolute; top: 0; left: 0; right: 0; bottom: 0;
    background: rgba(0, 212, 255, 0.15); border: 3px dashed #00d4ff;
    z-index: 100; justify-content: center; align-items: center;
    font-size: 1.5em; color: #00d4ff;
}
</style>
</head>
<body>

<div class="header">
    <h1>💬 曈曈</h1>
    <span class="status">● 在线</span>
</div>

<div class="chat-area" id="chatArea">
    <div class="message bot">
        <div class="sender">曈曈</div>
        你好，我是曈曈。可以和我聊天、发送代码、上传图片或PDF文件给我。
    </div>
</div>

<div class="input-area">
    <textarea id="userInput" placeholder="输入消息...（Shift+Enter换行，Enter发送）支持上传图片/PDF文件" 
              onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();sendMessage();}"></textarea>
    <div class="buttons">
        <div class="buttons-left">
            <input type="file" id="fileInput" 
                   accept=".jpg,.jpeg,.png,.gif,.bmp,.webp,.tiff,.pdf,.txt,.md,.log,.csv,.json,.xml,.yaml,.yml,.toml,.ini,.cfg,.py,.js,.ts,.html,.css,.sql,.sh,.bat,.java,.c,.cpp,.h,.go,.rs,.swift,.kt,.r,.m"
                   style="display:none" onchange="handleFileSelect(event)" multiple>
            <button class="btn-upload" onclick="document.getElementById('fileInput').click()">📎 上传文件</button>
            <span id="fileInfo"></span>
        </div>
        <div class="buttons-right">
            <button class="btn-clear" onclick="clearChat()">清屏</button>
            <button class="btn-send" onclick="sendMessage()">发送 (Enter)</button>
        </div>
    </div>
</div>

<div id="dropZone">📁 拖放文件到此处上传</div>

<script>
let pendingFiles = [];
// ★493.420 A158-3：统一游标轮询（单飞，仅带 since= 的 /replies 请求）
let replyCursor = 0;
let polling = false;
let pendingReplyTo = null;
let pendingMessageId = null;
const seenClientMsgIds = new Set();

// 拖拽上传支持
const dropZone = document.getElementById('dropZone');
document.addEventListener('dragover', function(e) {
    e.preventDefault();
    dropZone.style.display = 'flex';
});
document.addEventListener('dragleave', function(e) {
    if (e.relatedTarget === null) {
        dropZone.style.display = 'none';
    }
});
dropZone.addEventListener('drop', function(e) {
    e.preventDefault();
    dropZone.style.display = 'none';
    if (e.dataTransfer.files.length > 0) {
        processFiles(e.dataTransfer.files);
    }
});
dropZone.addEventListener('dragover', function(e) {
    e.preventDefault();
});

function handleFileSelect(event) {
    if (event.target.files.length > 0) {
        processFiles(event.target.files);
    }
}

function processFiles(files) {
    pendingFiles = [];
    const infoEl = document.getElementById('fileInfo');
    const names = [];
    // 与 accept 属性保持一致：支持图片/PDF/文本/代码/文档等多种格式
    const allowed = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'tiff', 'pdf',
                     'txt', 'md', 'log', 'csv', 'json', 'xml', 'yaml', 'yml', 'toml', 'ini', 'cfg',
                     'py', 'js', 'ts', 'html', 'css', 'sql', 'sh', 'bat',
                     'java', 'c', 'cpp', 'h', 'go', 'rs', 'swift', 'kt', 'r', 'm'];
    for (let i = 0; i < files.length; i++) {
        const file = files[i];
        const ext = file.name.split('.').pop().toLowerCase();
        if (allowed.includes(ext)) {
            pendingFiles.push(file);
            names.push(file.name);
        }
    }
    if (names.length > 0) {
        infoEl.textContent = '已选择: ' + names.join(', ');
    } else {
        infoEl.textContent = '不支持的文件类型（支持图片/PDF/文本/代码/文档等）';
    }
}

async function uploadFiles() {
    if (pendingFiles.length === 0) return [];
    
    const uploadedPaths = [];
    for (const file of pendingFiles) {
        const formData = new FormData();
        formData.append('file', file);
        try {
            const response = await fetch('/upload', {
                method: 'POST',
                body: formData
            });
            const data = await response.json();
            if (data.status === 'ok') {
                uploadedPaths.push(data.file_path);
            }
        } catch (e) {
            console.error('文件上传失败:', e);
        }
    }
    pendingFiles = [];
    document.getElementById('fileInfo').textContent = '';
    return uploadedPaths;
}

async function sendMessage() {
    const input = document.getElementById('userInput');
    const text = input.value.trim();
    
    // 先上传待上传的文件
    const filePaths = await uploadFiles();
    
    // 如果没有文字也没有文件，不发送
    if (!text && filePaths.length === 0) return;
    
    // 构建显示文本
    let displayText = text;
    if (filePaths.length > 0) {
        const fileNames = filePaths.map(p => p.split('/').pop().split('\\').pop());
        if (displayText) {
            displayText = displayText + '\n[已上传: ' + fileNames.join(', ') + ']';
        } else {
            displayText = '[已上传: ' + fileNames.join(', ') + ']';
        }
    }
    const clientMsgId = 'web:' + Date.now() + ':' + Math.random().toString(36).slice(2, 10);
    seenClientMsgIds.add(clientMsgId);
    
    // 显示用户消息（带 data-client-msg-id 供回显去重）
    if (displayText) {
        addMessage('user', '你', displayText, clientMsgId);
    }
    input.value = '';
    
    // 构建发送数据
    const sendData = { message: text || '', client_msg_id: clientMsgId };
    if (filePaths.length > 0) {
        sendData.file_paths = filePaths;
    }
    
    // 发送到后端
    try {
        const response = await fetch('/send', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(sendData)
        });
        if (response.ok) {
            const data = await response.json();
            pendingReplyTo = data.correlation_id || data.message_id || null;
            pendingMessageId = data.message_id || null;
            addThinking();
            pollReplies();
        }
    } catch (e) {
        addMessage('bot', '曈曈', '发送失败，请检查服务是否运行');
    }
}

function escapeHtml(str) {
    return (str || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function addMessage(type, sender, text, clientMsgId) {
    const area = document.getElementById('chatArea');
    const div = document.createElement('div');
    div.className = 'message ' + type;
    if (clientMsgId) {
        div.setAttribute('data-client-msg-id', clientMsgId);
    }
    
    // ★FIX: 先转义 HTML，防止用户输入/AI回复中的 <script>/<img> 等标签触发 XSS
    let content = escapeHtml(text || '');
    content = content.replace(/```(\w*)\n([\s\S]*?)```/g, '<pre>$2</pre>');
    content = content.replace(/\n/g, '<br>');
    
    const senderEl = document.createElement('div');
    senderEl.className = 'sender';
    senderEl.textContent = sender;
    div.appendChild(senderEl);
    
    const contentEl = document.createElement('div');
    contentEl.innerHTML = content;
    div.appendChild(contentEl);
    
    area.appendChild(div);
    area.scrollTop = area.scrollHeight;
}

function addThinking() {
    const area = document.getElementById('chatArea');
    if (document.getElementById('thinkingIndicator')) return 'thinkingIndicator';
    const div = document.createElement('div');
    div.className = 'thinking';
    div.id = 'thinkingIndicator';
    div.textContent = '💭 曈曈正在思考...';
    area.appendChild(div);
    area.scrollTop = area.scrollHeight;
    return 'thinkingIndicator';
}

function removeThinking(id) {
    const el = document.getElementById(id || 'thinkingIndicator');
    if (el) el.remove();
}

function roleDisplay(role) {
    if (role === 'star') return '星轨';
    if (role === 'lamp') return '路灯';
    if (role === 'owner') return '小林';
    if (role === 'guest') return '访客';
    return '你';
}

function renderReply(reply) {
    if (!reply) return;
    if (reply.role === 'user') {
        const cid = reply.client_msg_id || '';
        if (cid && seenClientMsgIds.has(cid)) return;
        if (cid) seenClientMsgIds.add(cid);
        const sender = reply.user_name || roleDisplay(reply.actor_role) || '你';
        addMessage('user', sender, reply.content, cid);
        return;
    }
    // ★493.421 A159-O2：仅当前轮 reply_to 严格匹配才消 thinking/清 pending（initiative 无 reply_to 不误消）
    if (pendingReplyTo && reply.reply_to && (reply.reply_to === pendingReplyTo || reply.reply_to === pendingMessageId)) {
        removeThinking();
        pendingReplyTo = null;
        pendingMessageId = null;
    }
    addMessage('bot', '曈曈', reply.content);
}

async function pollReplies() {
    if (polling) return;
    polling = true;
    try {
        const response = await fetch('/replies?since=' + replyCursor);
        const data = await response.json();
        const replies = data.replies || [];
        let maxSeq = replyCursor;
        for (const reply of replies) {
            if (reply && typeof reply.seq === 'number' && reply.seq > maxSeq) {
                maxSeq = reply.seq;
            }
            renderReply(reply);
        }
        if (typeof data.cursor === 'number') {
            if (data.cursor > replyCursor) replyCursor = data.cursor;
        } else if (maxSeq > replyCursor) {
            replyCursor = maxSeq;
        }
    } catch (e) {
        // 轮询失败保持游标不变，下次重试
    } finally {
        polling = false;
    }
}

function clearChat() {
    const area = document.getElementById('chatArea');
    area.innerHTML = '';
}

document.addEventListener('keydown', function(e) {
    if (e.ctrlKey && e.key === 'Enter') {
        e.preventDefault();
        sendMessage();
    }
});

// 单套轮询（单飞循环；sendMessage 只触发一次立即拉取，不另起循环）
setInterval(() => { pollReplies(); }, 1000);
</script>
</body>
</html>
"""

class WebChatHandler(BaseHTTPRequestHandler):
    """Web对话请求处理器"""

    def log_message(self, format, *args):
        pass
    def _check_origin(self) -> bool:
        """
        ★v24.0安全修复：只允许来自 localhost 的请求。
        防止本机恶意网页通过 CSRF 访问 5052 端口。
        175刀3：可信 Host 改由配置驱动（WEB_CHAT_ALLOWED_HOSTS，默认本机）；
        Origin 校验支持 http/https 双 scheme 白名单。
        ★493.491 P1-02：Host/Origin 精确匹配（urlsplit 严格解析，fail-closed）。
        """
        import sys as _sys
        _cfg = _sys.modules.get("config")
        _raw_allowed = (getattr(_cfg, "WEB_CHAT_ALLOWED_HOSTS",
                                ("127.0.0.1", "localhost"))
                        if _cfg is not None else ("127.0.0.1", "localhost"))
        if isinstance(_raw_allowed, str):
            _raw_allowed = _raw_allowed.replace(";", ",").split(",")
        try:
            _allowed = {str(_h).strip().lower() for _h in _raw_allowed
                        if str(_h).strip()}
        except Exception as _e:
            silent_exc(_e, where="functions.web_chat::_check_origin allowed_hosts",
                       level="debug")
            return False
        if not _allowed:
            return False
        _raw_host = self.headers.get('Host', None)
        if _raw_host is not None:
            _host_name = _m491_parse_host_header(_raw_host)
            if not _host_name or _host_name not in _allowed:
                return False
        _raw_origin = self.headers.get('Origin', None)
        if _raw_origin is not None:
            _origin_host = _m491_parse_origin_host(_raw_origin)
            if not _origin_host or _origin_host not in _allowed:
                return False
        return True
    def do_GET(self):
        if self.path == '/' or self.path == '/index.html':
            self._serve_html()
        elif self.path.startswith('/replies'):
            # ★493.267 A4：前缀匹配，保留 `_serve_replies` 内的 `?since=N` 解析
            #   （480 刀17 加 since 时用严格相等，带 query 永远 404）。
            # ★480 刀8（台账 S2）：`/replies` 此前**完全没有**同源校验 ——
            #   `_check_origin` 只挂在 `do_POST` 上。于是 DNS rebinding
            #   （evil.com 解析到 127.0.0.1，浏览器带 Host: evil.com 发请求）
            #   就能把 `_reply_queue` 里**全部对话回复**取走并清空。
            #   这里补上同一道校验；关开关可逐字回滚（WEB_CHAT_GUARD_REPLIES=False）。
            if _m480_guard_replies_on() and not self._check_origin():
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'Forbidden')
                return
            self._serve_replies()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if not self._check_origin():
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b'Forbidden')
            return
        if self.path == '/send':
            self._handle_send()
        elif self.path == '/upload':
            self._handle_upload()
        else:
            self.send_response(404)
            self.end_headers()

    def _serve_html(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(WEB_CHAT_HTML.encode('utf-8'))

    def _serve_replies(self):
        # ★480 刀17：解析可选 ?since=N（解析不了就当没传，回落旧行为）。
        _since = None
        try:
            from urllib.parse import parse_qs, urlparse
            _raw = parse_qs(urlparse(self.path).query).get("since", [None])[0]
            if _raw is not None:
                _since = int(_raw)
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="functions.web_chat::_serve_replies since",
                       level="debug")
        replies = pop_replies(since_id=_since)
        _cursor = max([int(r.get("seq") or 0) for r in replies
                       if isinstance(r, dict)], default=_since or 0)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        self.wfile.write(json.dumps({"replies": replies, "cursor": _cursor},
                                    ensure_ascii=False).encode('utf-8'))

    def _get_current_user_name(self):
        """从信息场获取当前活跃身份"""
        try:
            if hasattr(self.server, 'info_field') and self.server.info_field:
                pulse = self.server.info_field.get_current("persona.switched")
                if pulse and isinstance(pulse, dict):
                    user = pulse.get("payload", {}).get("current_user", "")
                    if user:
                        return user
        except Exception as e:
            silent_exc(e, where="functions.web_chat::_get_current_user_name L451", level="debug")
        return "访客"

    def _handle_upload(self):
        """处理文件上传"""
        # 解析multipart/form-data
        content_type = self.headers.get('Content-Type', '')
        if 'multipart/form-data' not in content_type:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps({"error": "需要multipart/form-data"}).encode('utf-8'))
            return

        # ★493.491 P1-05：Content-Length 严格解析 + 上限判定必须在 read 之前；
        #   非法（负数/非数字/非 ASCII 等）→ 400 JSON，且不创建上传目录/不读 body。
        content_length = _parse_content_length(
            self.headers.get('Content-Length', None))
        if content_length is None:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps(
                {"error": "非法的Content-Length"}).encode('utf-8'))
            return
        # 读取body
        # ★480 刀10（台账 S13）：此前**无任何大小上限**，整个 body 直接进内存
        #   ⇒ 一个超大 Content-Length 就能把进程撑爆（内存放大 DoS）。
        _m480_max = _m480_max_upload_bytes()
        if _m480_max > 0 and content_length > _m480_max:
            self.send_response(413)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps(
                {"error": f"文件过大: {content_length} > 上限 {_m480_max}"},
                ensure_ascii=False).encode('utf-8'))
            return
        body = self.rfile.read(content_length)

        # 提取boundary
        boundary_match = re.search(r'boundary=([^\s]+)', content_type)
        if not boundary_match:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps({"error": "缺少boundary"}).encode('utf-8'))
            return

        boundary = boundary_match.group(1).encode('utf-8')

        # 简单multipart解析
        parts = body.split(b'--' + boundary)
        saved_path = None

        for part in parts:
            if b'filename=' in part:  # type: ignore[possibly-unbound]
                # 提取文件名
                header_match = re.search(rb'filename="([^"]+)"', part)  # type: ignore[possibly-unbound]
                if not header_match:
                    continue
                filename = header_match.group(1).decode('utf-8', errors='replace')

                # 找到文件内容（两个\r\n\r\n之后）
                header_end = part.find(b'\r\n\r\n')
                if header_end == -1:
                    continue
                file_content = part[header_end + 4:]
                # ★FIX: 只剥离 multipart 分帧的单个末尾 CRLF，禁止 rstrip——
                #   否则会破坏图片/PDF 等二进制文件末尾恰好为 \r\n 的字节
                if file_content.endswith(b'\r\n'):
                    file_content = file_content[:-2]
                elif file_content.endswith(b'\n'):
                    file_content = file_content[:-1]

                # ★493.466 A189-3：白名单字符集重命名 + 随机后缀（防 NTFS ADS/非法字符/同秒覆盖）
                import os.path as _osp
                import uuid as _uuid
                _clean_filename = _m49466_sanitize_upload_name(filename)
                if not _clean_filename:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "非法文件名"}).encode('utf-8'))
                    return
                _stem466, _dot466, _ext466 = _clean_filename.partition(".")
                _rand466 = _uuid.uuid4().hex[:16]
                timestamp = int(time.time())
                safe_name = (f"{timestamp}_{_stem466}_{_rand466}"
                             + (f".{_ext466}" if _dot466 else ""))
                file_path = os.path.join(_UPLOAD_DIR, safe_name)
                # 确保最终路径在上传目录内
                _abs_upload = os.path.abspath(_UPLOAD_DIR)
                _abs_file = os.path.abspath(file_path)
                if not _abs_file.startswith(_abs_upload + os.sep):
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "路径非法"}).encode('utf-8'))
                    return
                # ★493.491 P1-05：上传目录仅在全部校验通过、真正落盘前创建（非法请求零副作用）
                os.makedirs(_UPLOAD_DIR, exist_ok=True)
                with open(file_path, 'wb') as f:
                    f.write(file_content)
                saved_path = file_path
                break

        if saved_path:
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps({
                "status": "ok",
                "file_path": saved_path,
                "file_name": safe_name  # type: ignore[possibly-unbound]
            }, ensure_ascii=False).encode('utf-8'))
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps({"error": "未找到文件"}).encode('utf-8'))

    def _handle_send(self):
        # ★493.491 P1-05：同一 Content-Length 严格解析 + 同一上传上限；校验通过才 read
        content_length = _parse_content_length(
            self.headers.get('Content-Length', None))
        if content_length is None:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps(
                {"error": "非法的Content-Length"}).encode('utf-8'))
            return
        _m480_max = _m480_max_upload_bytes()
        if _m480_max > 0 and content_length > _m480_max:
            self.send_response(413)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps(
                {"error": f"文件过大: {content_length} > 上限 {_m480_max}"},
                ensure_ascii=False).encode('utf-8'))
            return
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("invalid payload")
            message = data.get('message', '')
            if not isinstance(message, str):
                message = str(message or "")
            file_paths = data.get('file_paths', [])
            if not isinstance(file_paths, list):
                file_paths = []

            # ★493.420 A158：入口生成 message_id（=本轮 correlation_id）+ 元数据校验
            message_id = _m420_new_message_id()
            _client_msg_id = _m420_clean_text(data.get('client_msg_id'), 80)
            _session_in = _m420_clean_text(data.get('session_id'), 80)
            _role_raw = data.get('actor_role')
            _role_given = isinstance(_role_raw, str) and bool(_role_raw.strip())
            _role = _m420_clean_text(_role_raw, 32).lower() if _role_given else "owner"
            if _role not in _M420_ROLE_DISPLAY:
                _role = "owner"
            _is_test = data.get('is_test') is True
            if _is_test and not _m420_is_loopback_addr(getattr(self, 'client_address', None)):
                _is_test = False
            _m49482_cur_user = ("" if (_is_test or _role_given)
                                else self._get_current_user_name())
            _user_name = m49482_web_user_name(
                _is_test, _role_given, _role, _m49482_cur_user,
                _M420_ROLE_DISPLAY, _M420_TEST_ROLE_DISPLAY)
            _session_id = (_session_in or (_user_name or "用户"))[:80]
            if message:
                _m420_print_input(_user_name, _role, _session_id, message_id,
                                  _is_test, message)
                # ★493.458补正：最早 Web 入口记录用户原话（含皮层直答/快速路径轮次）
                try:
                    from nucleus.session_user_history import record_user_message as _m49458_rec
                    _m49458_rec(_session_id, message, correlation_id=message_id,
                                source="web_chat")
                except Exception as _e49458rec:
                    silent_exc(_e49458rec,
                               where="functions.web_chat::_handle_send session_history",
                               level="debug")
            if _is_test:
                try:
                    from nucleus.dialogue_process_trace import mark_test_cid as _m420_mark
                    _m420_mark(message_id, _role)
                except Exception as _e_mark:
                    silent_exc(_e_mark,
                               where="functions.web_chat::_handle_send mark_test_cid",
                               level="debug")

            if (message or file_paths) and hasattr(self.server, 'info_field') and hasattr(self.server, 'pulse_core'):
                parsed = {"text": message, "code_blocks": [], "file_paths": list(file_paths)}

                # 识别代码块
                code_pattern = r'```(\w*)\n(.*?)```'
                matches = re.findall(code_pattern, message, re.DOTALL)
                for lang, code in matches:
                    parsed["code_blocks"].append({
                        "language": lang or "python",
                        "code": code.strip(),
                    })
                if parsed["code_blocks"]:
                    parsed["text"] = re.sub(code_pattern, '【代码片段】', message, flags=re.DOTALL).strip()

                user_name = _user_name

                # ★286批刀5：用户通过 Web 对话出现 → 发射 presence（无摄像头时也"眼前有人"）。
                #   节流：同一 user 在 60s 内只发一次，避免每条消息都刷 presence。
                # ★493.483 A203-P0：M49482_TEST_PRESENCE_ISOLATED 开时测试轮不发真实 presence、
                #   不更新节流状态；M49482_PRESENCE_SCOPE_GUARD 开时 payload 带作用域字段。
                if not m49482_skip_test_presence(_is_test):
                    _m286_now = time.time()
                    _m286_last_ts = getattr(self.server, "_m286_last_presence_ts", 0.0)
                    _m286_last_user = getattr(self.server, "_m286_last_presence_user", "")
                    if user_name != _m286_last_user or (_m286_now - _m286_last_ts) >= 60.0:
                        self.server._m286_last_presence_ts = _m286_now
                        self.server._m286_last_presence_user = user_name
                        _m49482_pp = m49482_presence_payload(
                            {"user_name": user_name,
                             "detection_type": "web_chat_message"},
                            _is_test, _role, _session_id)
                        self.server.info_field.publish(self.server.pulse_core.emit(
                            source_organ="Web对话",
                            event_type=ChatEvent.USER_PRESENCE_DETECTED,
                            payload=_m49482_pp,
                            priority=7,
                            layer="L1"
                        ))

                # 发射文本消息
                if parsed["text"]:
                    # ★493.420 A158：先入队用户回显（先用户、后回复）
                    try:
                        push_user_message(
                            message or parsed["text"], user_name=_user_name,
                            actor_role=_role, session_id=_session_id,
                            message_id=message_id, client_msg_id=_client_msg_id,
                            source="web_chat")
                    except Exception as _e_push:
                        silent_exc(_e_push,
                                   where="functions.web_chat::_handle_send push_user_message",
                                   level="debug")
                    chat_pulse = self.server.pulse_core.emit(
                        source_organ="Web对话",
                        event_type=ChatEvent.MESSAGE,
                        payload={
                            "content": parsed["text"],
                            "original_input": message,
                            "user_name": user_name,
                            # ★487-3：合成流量标记（真实 Web 对话恒为 False；acc 测试桩置 True 供排除）
                            # ★493.420：测试轮 is_test=True 时 is_synthetic=True（沿用 acc 测试桩排除链）
                            "is_synthetic": bool(_is_test),
                            "is_complex": len(message) > 50,
                            "code_blocks": parsed["code_blocks"],
                            "file_paths": parsed["file_paths"],
                            # ★493.420 A158：本轮 ID 与测试身份/会话元数据
                            "correlation_id": message_id,
                            "message_id": message_id,
                            "client_msg_id": _client_msg_id,
                            "session_id": _session_id,
                            "actor_role": _role,
                            "is_test": bool(_is_test),
                            "source": "web_chat",
                        },
                        priority=5,
                        layer="L1"
                    )
                    self.server.info_field.publish(chat_pulse)

                # 处理上传的文件：直接发射视觉查询脉冲
                # ★480 刀7（台账 S1）：此前只判 `os.path.exists(fp)`，**没有路径沙箱**
                #   ⇒ 客户端在 POST /send 里传 `{"file_paths": ["C:/Users/x/身份证.jpg"]}`
                #   就能让任意本地文件被 OCR 进对话与长期记忆。
                #   现在只接受 `data/uploads/` 之下的文件（上传口写的就是这里）。
                for fp in file_paths:
                    if not os.path.exists(fp):
                        continue
                    _m480_ok, _m480_why = _m480_path_under_uploads(fp)
                    if not _m480_ok:
                        try:
                            _m480_lg().warning(
                                "[480刀7][路径沙箱] 拒绝 file_paths 越界: %s（%s）",
                                str(fp)[:200], _m480_why)
                        except Exception as _m480le:
                            silent_exc(_m480le,
                                       where="functions.web_chat::file_paths 沙箱日志",
                                       level="debug")
                        continue
                    ext = os.path.splitext(fp)[1].lower()
                    if ext in ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff'):
                        # 图片 → OCR
                        self.server.info_field.publish(self.server.pulse_core.emit(
                            source_organ="Web对话",
                            event_type=EyeEvent.VISUAL_QUERY,
                            payload={
                                "file_path": fp,
                                "user_name": user_name,
                                "task_type": "ocr",
                            },
                            priority=7,
                            layer="L1"
                        ))
                    elif ext == '.pdf':
                        # PDF → PDF提取
                        self.server.info_field.publish(self.server.pulse_core.emit(
                            source_organ="Web对话",
                            event_type=EyeEvent.VISUAL_QUERY,
                            payload={
                                "file_path": fp,
                                "user_name": user_name,
                                "task_type": "pdf",
                            },
                            priority=7,
                            layer="L1"
                        ))

            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps({
                "status": "sent",
                "message_id": message_id,
                "correlation_id": message_id,
                "session_id": _session_id,
            }, ensure_ascii=False).encode('utf-8'))
        except Exception as e:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

class WebChatServer:
    """Web对话窗口服务器"""

    def __init__(self, port: int = 5052):
        self.port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    def start(self, info_field=None, pulse_core=None):
        import os as _os
        import sys as _sys
        _cfg = _sys.modules.get("config")
        _bind_host = _os.environ.get("TTP_WEB_CHAT_BIND_HOST") or (
            getattr(_cfg, "WEB_CHAT_BIND_HOST", "127.0.0.1") if _cfg is not None else "127.0.0.1")
        self._server = ThreadingHTTPServer((_bind_host, self.port), WebChatHandler)
        self._server.info_field = info_field
        self._server.pulse_core = pulse_core
        self._running = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

        # 注册人脸检测监听
        if info_field:
            from nucleus.const import ChatEvent as _ChatEvent
            from nucleus.const import PersonaEvent as _PersonaEvent
            def on_persona_switched(pulse):
                user_name = pulse.get("payload", {}).get("current_user", "访客")  # ★T-118a
                self._server.current_user_name = user_name
            def on_user_presence(pulse):
                user_name = pulse.get("payload", {}).get("user_name", "访客")  # ★T-118a
                if user_name and user_name != "用户":
                    self._server.current_user_name = user_name
            def on_user_left(pulse):
                self._server.current_user_name = "访客"
            info_field.register_condition(
                organ_name="Web对话-人脸监听",
                event_types=[_PersonaEvent.SWITCHED, _ChatEvent.USER_PRESENCE_DETECTED, _ChatEvent.USER_LEFT],
                handler=lambda p: on_persona_switched(p) if p.get("event_type") == _PersonaEvent.SWITCHED else (on_user_presence(p) if p.get("event_type") == _ChatEvent.USER_PRESENCE_DETECTED else on_user_left(p))
            )

        # 确保上传目录存在
        os.makedirs(_UPLOAD_DIR, exist_ok=True)
        print(f"[Web对话] 对话窗口已启动 → http://localhost:{self.port}")

    def stop(self):
        self._running = False
        if self._server:
            self._server.shutdown()

if __name__ == "__main__":
    print("=== Web对话窗口自测 ===")
    server = WebChatServer(5052)
    server.start()
    print("请打开浏览器访问 http://localhost:5052")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
        print("已退出")
