# -*- coding: utf-8 -*-
"""493.344 刀3(A82)：进程内「输出相关性」旁路账（纯内存，不落盘、不碰 data/）。"""
from __future__ import annotations

import threading
from collections import OrderedDict

_CAP = 64
_lock = threading.Lock()
_data: "OrderedDict[str, tuple[float, str]]" = OrderedDict()
_latest: tuple[float, str] | None = None


def record(correlation_id: str, score: float, reason: str = "") -> None:
    global _latest
    _k = str(correlation_id or "") or "_"
    try:
        _s = float(score)
    except (TypeError, ValueError) as _e:
        __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
            _e, "output_quality.record", level="debug")
        return
    with _lock:
        _data[_k] = (_s, str(reason or ""))
        _data.move_to_end(_k)
        while len(_data) > _CAP:
            _data.popitem(last=False)
        _latest = (_s, _k)


def get(correlation_id: str) -> float | None:
    with _lock:
        _v = _data.get(str(correlation_id or ""))
        return None if _v is None else float(_v[0])


def latest() -> tuple[float, str] | None:
    with _lock:
        return _latest


def clear() -> None:
    global _latest
    with _lock:
        _data.clear()
        _latest = None
