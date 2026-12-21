# -*- coding: utf-8 -*-
"""493.405 知识路径白名单单一真源（标准库 only，纯函数，无 IO/网络/config）。"""
from __future__ import annotations

from typing import Any

CANONICAL_PATH_ROOTS = (
    "/身份", "/知识", "/技术", "/自我", "/本能",
    "/社会", "/自我理解", "/综合", "/时间", "/反思", "/推导",
)
#: 只登记，不入 valid_path
DESIGN_RESERVED_PATH_ROOTS = ("/对话管理", "/自我认知")
MAX_PATHS = 3
MAX_PATH_LEN = 120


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


def valid_path(p: Any) -> bool:
    """规范化后判长度≤120、无 ..、无 //、以 / 开头且段边界落在 11 规范根之一。"""
    _s = normalize_path(p)
    if _s is None or _s == "/" or len(_s) > MAX_PATH_LEN:
        return False
    if ".." in _s or "//" in _s or not _s.startswith("/"):
        return False
    return any(_s == _r or _s.startswith(_r + "/") for _r in CANONICAL_PATH_ROOTS)
