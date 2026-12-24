# -*- coding: utf-8 -*-
"""493.405 知识路径白名单单一真源（标准库 only，纯函数，无 IO/网络/config）。"""
from __future__ import annotations

from typing import Any

from nucleus._silent_except import silent_exc

CANONICAL_PATH_ROOTS = (
    "/身份", "/知识", "/技术", "/自我", "/本能",
    "/社会", "/自我理解", "/综合", "/时间", "/反思", "/推导",
)
#: 只登记，不入 valid_path
DESIGN_RESERVED_PATH_ROOTS = ("/对话管理", "/自我认知")
#: ★493.430 A164 白名单别名 V2（版本化；仅在 KNOWLEDGE_PATH_ALIAS_V2=True 时生效；
#: 只做“已知域→规范根”正向改写，不改 CANONICAL_PATH_ROOTS；安全校验仍在 valid_path 前置）
KNOWLEDGE_PATH_ALIAS_VERSION = "v2"
_KNOWLEDGE_PATH_ALIAS_V2 = (
    ("/实时信息", "/知识/实时信息"),
    ("/地理位置", "/知识/地理"),
    ("/地理", "/知识/地理"),
)
MAX_PATHS = 3
MAX_PATH_LEN = 120


def _m49430_alias_v2_on() -> bool:
    """★493.430：别名开关（默认 False → 逐字回旧 11 根白名单行为）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "KNOWLEDGE_PATH_ALIAS_V2", False))
    except Exception as _e430:
        silent_exc(_e430, where="knowledge_paths._m49430_alias_v2_on", level="debug")
        return False


def normalize_path(p: Any) -> str | None:
    """去首尾空白；长度>1 去尾斜杠；不折叠双斜杠、不解析 ..、不大小写折叠。"""
    if not isinstance(p, str):
        return None
    _s = p.strip()
    if not _s:
        return None
    if len(_s) > 1:
        _s = _s.rstrip("/")
    return _s


def resolve_path_alias(p: Any) -> str | None:
    """★493.430 A164：别名映射（版本化 v2；仅已知域前缀段边界正向改写，不动 .. / //）。"""
    _s = normalize_path(p)
    if _s is None:
        return None
    if not _m49430_alias_v2_on():
        return _s
    for _frm, _to in _KNOWLEDGE_PATH_ALIAS_V2:
        if _s == _frm or _s.startswith(_frm + "/"):
            return _to + _s[len(_frm):]
    return _s


def valid_path(p: Any) -> bool:
    """规范化后判长度≤120、无 ..、无 //、以 / 开头且段边界落在 11 规范根之一。

    ★493.430 A164：开关 KNOWLEDGE_PATH_ALIAS_V2=True 时，先做已知域→规范根别名归一，
    再按同一套安全检查/11 根判定（..、//、长度、斜杠边界等校验均保留不绕过）。
    """
    _s = normalize_path(p)
    if _s is None or _s == "/" or len(_s) > MAX_PATH_LEN:
        return False
    if ".." in _s or "//" in _s or not _s.startswith("/"):
        return False
    _mapped = resolve_path_alias(_s)
    if _mapped is None or len(_mapped) > MAX_PATH_LEN:
        return False
    if ".." in _mapped or "//" in _mapped or not _mapped.startswith("/"):
        return False
    return any(_mapped == _r or _mapped.startswith(_r + "/") for _r in CANONICAL_PATH_ROOTS)
