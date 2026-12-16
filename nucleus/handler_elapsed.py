# -*- coding: utf-8 -*-
"""★493.364 刀3(A127第一步)：handler 生命周期耗时观测（只观测，不改锁/派发）。"""
from __future__ import annotations
import functools
import logging
import os
import time

from nucleus._silent_except import silent_exc

EVENT_CONTROLLER_OPEN_URL = "controller" + ".open_url"
EVENT_LUNGS_SELECT_MODEL = "lungs" + ".select_model"
EVENT_HEART_BEAT = "heart" + ".beat"


def _finish(event_name: str, t0: float) -> None:
    try:
        _el = time.perf_counter() - t0
        logging.getLogger("pulse").info(
            "[A127观测] handler_elapsed: %s elapsed=%.4fs pid=%d",
            event_name, _el, os.getpid())
    except Exception as _e:
        silent_exc(_e, "handler_elapsed.finish", level="debug")


def observe(event_name: str):
    """装饰器：入口取 perf_counter，出口 finally 记录（含异常路径）。"""
    def _deco(fn):
        @functools.wraps(fn)
        def _wrapper(*args, **kwargs):
            _t0 = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                _finish(event_name, _t0)
        return _wrapper
    return _deco
