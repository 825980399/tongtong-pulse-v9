# -*- coding: utf-8 -*-
"""493.469 A184-6：关键路径单行结构化阶段观测（只观测、不改业务决策）。

统一格式（便于 grep/聚合，禁止落大 prompt）：
    [A184-6][stage] event=<event> stage=<stage> dur_ms=<f> lock_wait_ms=<f>
    budget_ms=<n> degraded=<bool> fallback=<bool> ext_io_ms=<f>

开关：config.A184_LOCK_STAGE_OBSERVE（默认 True；False 完全关闭新增日志）。
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from nucleus._silent_except import silent_exc

logger = logging.getLogger("pulse.module.stage_observe")

_TL = threading.local()


def _switch_on() -> bool:
    try:
        import config as _cfg
        return bool(getattr(_cfg, "A184_LOCK_STAGE_OBSERVE", True))
    except Exception as _e_sw1:
        silent_exc(_e_sw1, where="stage_observe._switch_on", level="debug")
        return True


def set_thread_lock_wait(ms: float) -> None:
    """InfoField 器官锁 acquire 后写入当前线程最近一次锁等待（ms）。"""
    try:
        _TL.last_lock_wait_ms = max(0.0, float(ms or 0.0))
    except (TypeError, ValueError) as _e_sw2:
        silent_exc(_e_sw2, where="stage_observe.set_thread_lock_wait", level="debug")
        _TL.last_lock_wait_ms = 0.0


def get_thread_lock_wait() -> float:
    """读取当前线程最近一次器官锁等待（ms）；无记录为 0.0。"""
    try:
        return float(getattr(_TL, "last_lock_wait_ms", 0.0) or 0.0)
    except (TypeError, ValueError) as _e_sw3:
        silent_exc(_e_sw3, where="stage_observe.get_thread_lock_wait", level="debug")
        return 0.0


def observe_stage(event: str, stage: str, duration_ms: float, *,
                  budget_ms: Any = None,
                  degraded: bool = False,
                  fallback: bool = False,
                  ext_io_ms: float = 0.0,
                  lock_wait_ms: float | None = None,
                  extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """输出单行结构化阶段日志；开关关闭返回 None（零日志）。"""
    if not _switch_on():
        return None
    try:
        _dur = round(float(duration_ms or 0.0), 1)
        _lw = round(float(get_thread_lock_wait() if lock_wait_ms is None else lock_wait_ms), 1)
        _io = round(float(ext_io_ms or 0.0), 1)
        _budget = "" if budget_ms is None else str(int(float(budget_ms)))
        _rec: dict[str, Any] = {
            "event": str(event or ""),
            "stage": str(stage or ""),
            "dur_ms": _dur,
            "lock_wait_ms": _lw,
            "budget_ms": None if budget_ms is None else int(float(budget_ms)),
            "degraded": bool(degraded),
            "fallback": bool(fallback),
            "ext_io_ms": _io,
        }
        _extra_txt = ""
        if isinstance(extra, dict):
            _pairs = []
            for _k, _v in list(extra.items())[:8]:
                if isinstance(_v, (int, float, bool, str)) and len(str(_v)) <= 80:
                    _pairs.append(f"{_k}={_v}")
                    _rec[str(_k)] = _v
            if _pairs:
                _extra_txt = " " + " ".join(_pairs)
        logger.info(
            "[A184-6][stage] event=%s stage=%s dur_ms=%.1f lock_wait_ms=%.1f "
            "budget_ms=%s degraded=%s fallback=%s ext_io_ms=%.1f%s",
            _rec["event"], _rec["stage"], _dur, _lw, _budget,
            _rec["degraded"], _rec["fallback"], _io, _extra_txt,
        )
        return _rec
    except Exception as _e_sw4:
        silent_exc(_e_sw4, where="stage_observe.observe_stage", level="debug")
        return None
