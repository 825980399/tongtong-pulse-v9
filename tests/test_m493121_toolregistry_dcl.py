# -*- coding: utf-8 -*-
"""★493.121 刀2（M-3）：`get_tool_registry` 双检锁 —— 3 例（任务书 §3.3）。

真判据是**构造次数 == 1**（只断言 `id()` 相同抓不到"先造两个再覆盖"）。
"""
from __future__ import annotations

import os
import sys
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.tooling import ToolRegistry as _TR  # noqa: E402


def _reset():
    _TR._tool_registry = None


def test_dcl_concurrent_same_id(monkeypatch):
    """8 线程 × 200 次 ⇒ 所有返回对象 `id()` 相同。"""
    _reset()
    _ids: list[int] = []
    _ids_lock = threading.Lock()

    def _worker():
        _local = []
        for _ in range(200):
            _local.append(id(_TR.get_tool_registry()))
        with _ids_lock:
            _ids.extend(_local)

    _ts = [threading.Thread(target=_worker) for _ in range(8)]
    for _t in _ts:
        _t.start()
    for _t in _ts:
        _t.join()

    assert len(_ids) == 1600
    assert len(set(_ids)) == 1, "并发下不得出现多个实例"


def test_dcl_ctor_called_once(monkeypatch):
    """构造计数器 == 1（DCL 的真判据）。"""
    _reset()
    _cnt = {"n": 0}
    _orig = _TR.ToolRegistry.__init__

    def _spy(self, *a, **k):
        _cnt["n"] += 1
        _orig(self, *a, **k)

    monkeypatch.setattr(_TR.ToolRegistry, "__init__", _spy)
    _ids = []
    for _ in range(50):
        _ids.append(id(_TR.get_tool_registry()))
    assert _cnt["n"] == 1, "构造次数必须为 1，实际 %d" % _cnt["n"]
    assert len(set(_ids)) == 1


def test_dcl_reset_then_concurrent_once(monkeypatch):
    """复位 `_tool_registry=None` 后再并发一次 ⇒ 构造计数仍为 1。"""
    _reset()
    _cnt = {"n": 0}
    _orig = _TR.ToolRegistry.__init__

    def _spy(self, *a, **k):
        _cnt["n"] += 1
        _orig(self, *a, **k)

    monkeypatch.setattr(_TR.ToolRegistry, "__init__", _spy)
    _reset()

    _barrier = threading.Barrier(8)

    def _worker():
        _barrier.wait(5.0)          # 尽量让 8 个线程同时进 `if`
        _TR.get_tool_registry()

    _ts = [threading.Thread(target=_worker) for _ in range(8)]
    for _t in _ts:
        _t.start()
    for _t in _ts:
        _t.join()

    assert _cnt["n"] == 1, "复位后并发构造次数必须为 1，实际 %d" % _cnt["n"]
