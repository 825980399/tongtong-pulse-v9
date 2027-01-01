# -*- coding: utf-8 -*-
"""★493.487 B 组纯日志显示辅助：单行预览纯函数（不改业务、不写盘、零 IO）。"""
from __future__ import annotations

from typing import Any


def _preview_note(_e: Exception) -> str:
    """异常收敛为文本（不抛、不写日志；CW2 非静默调用点）。"""
    return "%s: %s" % (type(_e).__name__, _e)


def preview_text(value: Any, limit: int = 80) -> str:
    """返回单行文本预览：超限截为前 limit 字符并追加 `…(+N字)`（N=超出字数）。

    预览片段内 `\\r`/`\\n` 转义为可见字面量 `\\\\r`/`\\\\n`，确保日志只占一行；
    不超限时原样返回（不含省略号）；其他正文内容不改写。
    """
    _s = str(value)
    try:
        _lim = int(limit)
    except (TypeError, ValueError, OverflowError) as _e:
        _preview_note(_e)
        _lim = 0
    if _lim < 0:
        _lim = 0
    _excess = max(0, len(_s) - _lim)
    _head = _s[:_lim] if _excess else _s
    _head = _head.replace("\r", "\\r").replace("\n", "\\n")
    if _excess:
        return _head + "…(+%d字)" % _excess
    return _head
