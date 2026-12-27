# -*- coding: utf-8 -*-
"""493.458补正：进程内会话用户原话记录（纯内存、按 session_id 隔离、无 IO/无 LLM）。

供最早公共入口（Web 输入 / 大脑皮层 _on_chat_message / 内在世界请求入口）写入，
供 N4 本地 composer 构造 context（会话内第一句话回溯）只读；不落盘、不跨 session。
"""
from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_SESSIONS: dict[str, list[dict]] = {}
_MAX_PER_SESSION = 50
_MAX_SESSIONS = 128


def record_user_message(session_id: str, message: str, *,
                        correlation_id: str = "", source: str = "") -> bool:
    """记录一条用户原话；无 session_id 或空文本返回 False。同 cid+同文自动去重。"""
    _sid = str(session_id or "").strip()[:80]
    _text = str(message or "").strip()[:200]
    if not _sid or not _text:
        return False
    _cid = str(correlation_id or "").strip()[:80]
    _now = time.time()
    with _LOCK:
        _entries = _SESSIONS.get(_sid)
        if not isinstance(_entries, list):
            _entries = []
            _SESSIONS[_sid] = _entries
        if _cid and any(_e.get("cid") == _cid and _e.get("text") == _text
                        for _e in _entries if isinstance(_e, dict)):
            return False
        if _entries:
            _last = _entries[-1]
            if (isinstance(_last, dict)
                    and _last.get("text") == _text
                    and (not _cid or not _last.get("cid"))
                    and (_now - float(_last.get("ts", 0) or 0)) <= 2.0):
                if _cid and not _last.get("cid"):
                    _last["cid"] = _cid
                return False
        _entries.append({"text": _text, "cid": _cid,
                         "source": str(source or "")[:40], "ts": _now})
        if len(_entries) > _MAX_PER_SESSION:
            del _entries[:-_MAX_PER_SESSION]
        if len(_SESSIONS) > _MAX_SESSIONS:
            for _old in list(_SESSIONS.keys())[:len(_SESSIONS) - _MAX_SESSIONS]:
                _SESSIONS.pop(_old, None)
        return True


def get_user_messages(session_id: str) -> list[str]:
    """按 session_id 读取用户原话列表；无 session_id 或无记录返回 []。"""
    _sid = str(session_id or "").strip()[:80]
    if not _sid:
        return []
    with _LOCK:
        _entries = _SESSIONS.get(_sid)
        if not isinstance(_entries, list):
            return []
        return [str(_e.get("text") or "") for _e in _entries
                if isinstance(_e, dict) and str(_e.get("text") or "").strip()]


def reset_session_user_history(session_id: str | None = None) -> None:
    """测试隔离用：清空指定 session 或全部内存记录。"""
    with _LOCK:
        if session_id is None:
            _SESSIONS.clear()
        else:
            _SESSIONS.pop(str(session_id or "").strip()[:80], None)
