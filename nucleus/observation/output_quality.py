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


def latest(consume: bool = False) -> tuple[float, str] | None:
    """取最近一次记录。

    ★493.344 验收补（星轨）：原实现返回全局 `_latest` 且**永不消费**，而调用方
    （`pulse_inner_world_support._rule_reason` 尾部的入池判定）并没有把本轮
    correlation_id 传进来 ⇒ 读到的是「上一轮」的分数，实测两种错法：
      · 上一轮 0.30 → 本轮好答案被判不入池（误杀）
      · 上一轮 0.95 → 本轮模板复读被判入池（误放垃圾）
    故加 `consume`：入池判定处必须传 True，读一次即失效，杜绝跨轮串值。
    真正「按轮精确对齐」需把 correlation_id 贯通到入池侧，属 A82 残留，单独立项。
    """
    global _latest
    with _lock:
        _v = _latest
        if consume:
            _latest = None
        return _v


def clear() -> None:
    global _latest
    with _lock:
        _data.clear()
        _latest = None
