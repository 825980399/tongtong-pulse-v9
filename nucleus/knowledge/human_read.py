# -*- coding: utf-8 -*-
"""★493.269 A1：human_read 形态判定与生成（单一真相源）。

内部/代码型按**形状**判，不看名字；human_read 只生成一句人话，不参与 checksum。
"""
from __future__ import annotations

import re

from nucleus._silent_except import silent_exc

_CAMEL = re.compile(r"[A-Z][a-z]+[A-Z][a-zA-Z]*")
_BAD_MARKERS = ("·自动生成", "说明书", "是框架中", "是框架的")
_BAD_PATHS = ("data/", "data\\", ".json", "self_index", "event_ledger",
              "_ir_", "def ", "class ", "node:")
# ★493.269b A4：与 _sanitize_answer 同一套形态标记（严格门关闭时回 269 行为）
_M269B_MARKERS = ("[静默·心声]", "[静默", "[心声", "[主动学习", "[深度探索",
                  "[自我理解·", "（缺口补学）")


def _m269b_on() -> bool:
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M269B_STRICT_GATE", True))
    except Exception as _e:
        silent_exc(_e, where="human_read._m269b_on", level="debug")
        return True
_HAN = re.compile(r"[\u4e00-\u9fff]")


def is_internal_value(value) -> bool:
    """A1：按形状判内部/代码型（命中任一即 True）。"""
    s = str(value or "").strip()
    if not s:
        return True
    if s.startswith("[") or s.startswith("【"):
        return True
    if _m269b_on() and any(m in s for m in _M269B_MARKERS):
        return True
    if any(m in s for m in _BAD_MARKERS):
        return True
    if _CAMEL.search(s):
        return True
    if any(p in s for p in _BAD_PATHS):
        return True
    return False


def make_human_read(value) -> str | None:
    """A1：内部/代码型 → None；否则取一句 ≤60 字中文陈述。失败也 None。"""
    s = str(value or "").strip()
    if is_internal_value(s):
        return None
    s = re.sub(r"[`*#>|]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.split(r"[。！？；\n]", s, 1)[0].strip()
    if len(s) > 60:
        s = s[:60]
    if len(s) < 6 or not _HAN.search(s):
        return None
    return s
