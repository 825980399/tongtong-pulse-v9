# -*- coding: utf-8 -*-
"""★493.466 A189-1：一次性本地人工执行确认令牌（进程内、不可伪造、短 TTL、绑定代码哈希、单次消费）。

设计红线（任务书 §A189-1）：
- 默认安全：没有有效令牌一律拒绝，不依赖任何“默认关”开关保留旧自动执行；
- 令牌只能由受信任本地交互式入口签发（channel ∈ local_cli/local_tty/local_console
  且本地交互判定为真）；聊天/Web/企微/脉冲 payload 里的 `human_confirmed=True` 等字段
  **不作为凭据**，必须持有服务端签发的一次性随机令牌；
- 令牌绑定待执行代码的 SHA-256，缺/空/伪造/代码不匹配/过期/重放一律拒绝。
"""
from __future__ import annotations

import hashlib
import secrets
import sys
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc

DEFAULT_TTL_S = 60.0
LOCAL_CHANNELS = ("local_cli", "local_tty", "local_console")
_MAX_TOKENS = 256

_LOCK = threading.Lock()
_TOKENS: dict[str, dict[str, Any]] = {}


def _code_digest(code: str) -> str:
    return hashlib.sha256(str(code or "").encode("utf-8", errors="replace")).hexdigest()


def is_local_interactive(channel: str = "local_cli",
                         interactive: bool | None = None) -> bool:
    """仅在受信任本地渠道 + 交互式判定为真时返回 True。

    `interactive` 为 None 时检查 `sys.stdin.isatty()`（生产默认）；
    显式传 True/False 仅供受控单测 stub（聊天/Web/企微路径不会读 payload 传它）。
    """
    _ch = str(channel or "").strip().lower()
    if _ch not in LOCAL_CHANNELS:
        return False
    if interactive is not None:
        return bool(interactive)
    try:
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except Exception as _e:
        silent_exc(_e, where="execution_confirmation.is_local_interactive", level="debug")
        return False


def _purge_expired(now: float) -> None:
    if len(_TOKENS) <= _MAX_TOKENS:
        _expired = [k for k, v in _TOKENS.items()
                    if float(v.get("expires_at") or 0.0) < now]
        for _k in _expired[:32]:
            _TOKENS.pop(_k, None)
        return
    _expired = [k for k, v in _TOKENS.items()
                if float(v.get("expires_at") or 0.0) < now]
    for _k in _expired:
        _TOKENS.pop(_k, None)
    while len(_TOKENS) >= _MAX_TOKENS and _TOKENS:
        _oldest = next(iter(_TOKENS), None)
        if _oldest is None:
            break
        _TOKENS.pop(_oldest, None)


def issue_local_confirmation(code: str, *,
                             channel: str = "local_cli",
                             ttl_s: float = DEFAULT_TTL_S,
                             interactive: bool | None = None,
                             now: float | None = None) -> str | None:
    """受信任本地人工确认入口：签发一次性执行令牌；非本地/非交互/空代码返回 None。"""
    if not isinstance(code, str) or not code.strip():
        return None
    if not is_local_interactive(channel, interactive):
        return None
    try:
        _ttl = float(ttl_s)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="execution_confirmation.issue_local_confirmation.ttl", level="debug")
        _ttl = DEFAULT_TTL_S
    if _ttl <= 0:
        return None
    _now = time.time() if now is None else float(now)
    _token = secrets.token_urlsafe(32)
    with _LOCK:
        _purge_expired(_now)
        if len(_TOKENS) >= _MAX_TOKENS:
            _oldest = next(iter(_TOKENS), None)
            if _oldest is not None:
                _TOKENS.pop(_oldest, None)
        _TOKENS[_token] = {
            "code_hash": _code_digest(code),
            "expires_at": _now + _ttl,
            "issued_at": _now,
            "channel": str(channel or "").strip().lower(),
            "used": False,
        }
    return _token


def validate_confirmation(token: Any, code: str, *,
                          now: float | None = None,
                          consume: bool = True) -> tuple[bool, str]:
    """校验一次性确认令牌（默认消费；`consume=False` 仅预检不消费）。

    返回 (ok, reason)，reason ∈ ok / missing_token / invalid_token /
    confirmation_expired / confirmation_code_mismatch / confirmation_already_used。
    """
    if not isinstance(token, str) or not token.strip():
        return False, "missing_token"
    _now = time.time() if now is None else float(now)
    _digest = _code_digest(code)
    with _LOCK:
        _rec = _TOKENS.get(token.strip())
        if not isinstance(_rec, dict):
            return False, "invalid_token"
        if _rec.get("used") is True:
            return False, "confirmation_already_used"
        if _now > float(_rec.get("expires_at") or 0.0):
            _TOKENS.pop(token.strip(), None)
            return False, "confirmation_expired"
        if _rec.get("code_hash") != _digest:
            return False, "confirmation_code_mismatch"
        if consume:
            _rec["used"] = True
            _TOKENS.pop(token.strip(), None)
        return True, "ok"


def reset_execution_confirmations() -> None:
    """清空所有未消费令牌（仅测试/停用清理用）。"""
    with _LOCK:
        _TOKENS.clear()


def active_confirmation_count() -> int:
    with _LOCK:
        return len(_TOKENS)


# 兼容别名（调用方/文档用不同命名时均可解析）
issue_execution_confirmation = issue_local_confirmation
validate_execution_confirmation = validate_confirmation
