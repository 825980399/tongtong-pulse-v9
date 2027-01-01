# -*- coding: utf-8 -*-
"""★493.483 A203-P0 真相地基一：测试身份隔离 / 反假绿 / 日志口径辅助。

纯函数、无 IO、默认关逐字旧行为；所有开关调用时读 config（禁止模块导入期缓存）。
"""
from __future__ import annotations

from typing import Any

from nucleus._silent_except import silent_exc

_TEST_IDENTITY_NAMES = frozenset({"测试"})
_PLACEHOLDER_USERS = ("", "访客", "用户", "unknown")
_ANTI_GREEN_VERSION = "anti_green_v1"


def m49482_flag(name: str, default: bool = False) -> bool:
    try:
        import config as _c
        return bool(getattr(_c, name, default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="truth_foundation.m49482_flag", level="debug")
        return bool(default)


def m49482_anti_green_on() -> bool:
    return m49482_flag("M49482_ANTI_GREEN")


def m49482_attach_criteria(result: Any, force: bool = False) -> Any:
    """WP2 总闸开时在返回 dict 顶层加 criteria_version（关时不碰原对象）。

    `force=True` 供子进程 worker 使用：父进程以任务标记传入总闸状态，
    不依赖子进程重新 import config 时的默认值。
    """
    try:
        if ((force or m49482_anti_green_on()) and isinstance(result, dict)
                and "criteria_version" not in result):
            result["criteria_version"] = _ANTI_GREEN_VERSION
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="truth_foundation.m49482_attach_criteria", level="debug")
    return result


def m49482_default_user() -> str:
    try:
        import config as _c
        _v = str(getattr(_c, "PULSE_DEFAULT_USER", "") or "").strip()
        return _v or "小林"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="truth_foundation.m49482_default_user", level="debug")
        return "小林"


def m49482_is_test_identity(name: Any) -> bool:
    _s = str(name or "").strip()
    return bool(_s) and (_s in _TEST_IDENTITY_NAMES or _s.startswith("测试"))


def m49482_is_placeholder_user(name: Any) -> bool:
    _s = str(name or "").strip()
    return _s in _PLACEHOLDER_USERS or m49482_is_test_identity(_s)


def m49482_is_test_scope(payload: Any) -> bool:
    """判定事件是否属于测试作用域（is_test / scope / 测试显示名 / actor_role）。"""
    if not isinstance(payload, dict):
        return False
    if payload.get("is_test") is True:
        return True
    if str(payload.get("scope") or "").strip().lower() == "test":
        return True
    if m49482_is_test_identity(payload.get("user_name")):
        return True
    if m49482_is_test_identity(payload.get("current_user")):
        return True
    _role = str(payload.get("actor_role") or "").strip().lower()
    return _role in ("test", "tester", "test_owner", "test_guest", "test_star", "test_lamp")


def m49482_identity_iso_on() -> bool:
    return (m49482_flag("M49482_TEST_PRESENCE_ISOLATED")
            or m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT"))


def m49482_skip_test_presence(is_test: Any) -> bool:
    return bool(is_test) and m49482_flag("M49482_TEST_PRESENCE_ISOLATED")


def m49482_presence_payload(payload: dict, is_test: Any,
                            actor_role: Any, session_id: Any) -> dict:
    if not m49482_flag("M49482_PRESENCE_SCOPE_GUARD"):
        return payload
    _p = dict(payload or {})
    _p["is_test"] = bool(is_test)
    _p["actor_role"] = str(actor_role or "")
    _p["session_id"] = str(session_id or "")
    return _p


def m49482_persona_payload(payload: dict, source: Any = None) -> dict:
    if not m49482_flag("M49482_PRESENCE_SCOPE_GUARD"):
        return payload
    _p = dict(payload or {})
    _src = source if isinstance(source, dict) else {}
    _p["is_test"] = bool(_src.get("is_test") is True or _p.get("is_test") is True)
    _p["actor_role"] = str(_src.get("actor_role") or _p.get("actor_role") or "")
    _p["session_id"] = str(_src.get("session_id") or _p.get("session_id") or "")
    return _p


def m49482_web_user_name(is_test: Any, role_given: bool, role: str,
                         current_name: Any, role_display: dict,
                         test_role_display: dict) -> str:
    if is_test:
        return str(test_role_display.get(role, "测试"))
    if role_given:
        return str(role_display.get(role, "访客"))
    if not m49482_identity_iso_on():
        return current_name
    _cur = str(current_name or "").strip()
    if m49482_is_placeholder_user(_cur):
        return m49482_default_user()
    return _cur


def m49482_console_message_user(explicit_user: Any, current_name: Any,
                                is_test: Any = False) -> str:
    if explicit_user is not None and str(explicit_user).strip():
        return str(explicit_user).strip()
    if is_test is True:
        return "测试"
    _cur = str(current_name or "").strip()
    if m49482_is_placeholder_user(_cur):
        return m49482_default_user()
    return _cur


def m49482_ctx_user_name(payload: Any) -> str:
    """PulseInnerWorld ctx.user_name 取值：消息级优先，不沿用测试全局名。"""
    _pl = payload if isinstance(payload, dict) else {}
    if not m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT"):
        return _pl.get("user_name", "用户")
    _u = _pl.get("user_name")
    _su = "" if _u is None else str(_u).strip()
    if _pl.get("is_test") is True:
        return _su or "测试"
    if m49482_is_placeholder_user(_su):
        return m49482_default_user()
    return _su


def m49482_cortex_user_name(payload: Any) -> str:
    if not m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT"):
        _pl = payload if isinstance(payload, dict) else {}
        return _pl.get("user_name", "用户")
    return m49482_ctx_user_name(payload)


def m49482_test_text_guard_on() -> bool:
    return (m49482_flag("M49482_MESSAGE_IDENTITY_CONTEXT")
            or m49482_flag("M49482_TEST_PRESENCE_ISOLATED"))


def m49482_rule_reason_user_name(user_name: Any) -> Any:
    if not m49482_test_text_guard_on():
        return user_name
    if m49482_is_test_identity(user_name):
        return "本轮测试会话参与者"
    return user_name


def m49482_who_display_name(user_name: Any) -> Any:
    if not m49482_test_text_guard_on():
        return user_name
    if m49482_is_test_identity(user_name):
        return "本轮测试会话参与者"
    return user_name


def m49482_chat_guard_active() -> bool:
    return m49482_flag("M49482_PRESENCE_SCOPE_GUARD")


def m49482_presence_guard_skip(payload: Any) -> bool:
    return m49482_flag("M49482_PRESENCE_SCOPE_GUARD") and m49482_is_test_scope(payload)
