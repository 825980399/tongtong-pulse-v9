#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.86 刀6（活账 #9.5）：故障注入**原语库**（仅测试可 import）。

## 与既有 `tools/m49351_fault_inject.py` 的分工

| 模块 | 层次 | 内容 |
|---|---|---|
| `tools/m49351_fault_inject.py` | **系统级场景** | disk_full / disk_readonly / cpu_spike / organ_death / llm_network_down（跑真故障演练） |
| **本模块** | **原语级** | 延迟 / 异常 / 取消 / 队列满 / 半写（给单测注入用，可在进程内 toggle） |

## 生产环境守卫

模块 import 时检查：若处于**生产运行态**（`PULSE_FRAMEWORK_RUNNING=1` 或
`ENABLE_FAULT_INJECTION=False`），**直接 raise**，保证生产 import 不可用。

## 五类原语

| 原语 | 语义 |
|---|---|
| `inject_delay` | 让目标可调用多睡 N 秒（模拟慢盘/慢网） |
| `inject_exception` | 让目标抛指定异常（模拟崩溃） |
| `inject_cancel` | 让目标返回 `None` 并标记 cancelled（模拟被取消） |
| `inject_queue_full` | 提供一个「容量 N、满了拒」的假队列（模拟背压） |
| `inject_half_write` | 提供一个「写一半就断」的假文件对象（模拟半写） |

所有原语都支持 `with` 上下文（`@contextlib.contextmanager`），退出时**自动还原**。
"""
from __future__ import annotations

import contextlib
import os
import sys
import time
from typing import Any, Callable, Iterator

# ── 生产环境守卫（**关键**：生产 import 必须失败）──
if os.environ.get("PULSE_FRAMEWORK_RUNNING") == "1":
    raise RuntimeError(
        "[fault_inject] 生产运行态禁止 import 故障注入原语（PULSE_FRAMEWORK_RUNNING=1）")
try:
    import config as _cfg_fi

    if not bool(getattr(_cfg_fi, "ENABLE_FAULT_INJECTION", True)):
        raise RuntimeError(
            "[fault_inject] ENABLE_FAULT_INJECTION=False，故障注入已禁用")
except ImportError as _e_cfg:  # noqa: BLE001
    # 允许在无 config 的最小环境（纯单测）加载；本模块刻意零项目依赖，
    # 故不引 nucleus.silent_exc（会破坏「生产 import 必须失败」的轻量性）。
    sys.stderr.write(f"[fault_inject] 无 config，跳过 ENABLE_FAULT_INJECTION 检查: "
                     f"{type(_e_cfg).__name__}\n")


@contextlib.contextmanager
def inject_delay(seconds: float = 0.1) -> Iterator[dict]:
    """① 延迟：给调用方一个「睡 N 秒」的函数（模拟慢 IO/慢网）。"""
    _sec = max(0.0, float(seconds))

    def _sleep(*_a: Any, **_k: Any) -> None:
        time.sleep(_sec)

    _ctx = {"kind": "delay", "seconds": _sec, "fn": _sleep}
    yield _ctx


@contextlib.contextmanager
def inject_exception(exc: BaseException | None = None) -> Iterator[Callable[..., Any]]:
    """② 异常：返回一个「调用即抛」的函数。"""
    _exc = exc or RuntimeError("injected fault: exception")

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise _exc

    yield _raise


@contextlib.contextmanager
def inject_cancel() -> Iterator[dict]:
    """③ 取消：返回「取消标记 + 返回 None 的假任务」。"""
    _ctx = {"kind": "cancel", "cancelled": True,
            "fn": lambda *_a, **_k: None}
    yield _ctx


@contextlib.contextmanager
def inject_queue_full(capacity: int = 1) -> Iterator[dict]:
    """④ 队列满：提供一个「容量 N、满了 `put` 返回 False」的假队列。"""
    _cap = max(1, int(capacity))
    _q: list = []

    def _put(item: Any) -> bool:
        if len(_q) >= _cap:
            return False
        _q.append(item)
        return True

    def _get() -> Any:
        return _q.pop(0) if _q else None

    _ctx = {"kind": "queue_full", "capacity": _cap,
            "qsize": lambda: len(_q), "put": _put, "get": _get,
            "is_full": lambda: len(_q) >= _cap}
    yield _ctx


class _HalfWriter:
    """⑤ 半写：写到第 `limit` 字节后开始抛 `OSError`（模拟磁盘/管道中断）。"""

    def __init__(self, limit: int = 4) -> None:
        self._limit = max(0, int(limit))
        self._n = 0
        self.closed = False
        self.data = bytearray()

    def write(self, b: Any) -> int:
        if self.closed:
            raise ValueError("I/O operation on closed half-writer")
        _raw = bytes(b) if not isinstance(b, (bytes, bytearray)) else bytes(b)
        _remain = self._limit - self._n
        if _remain <= 0:
            raise OSError("injected half-write: device full")
        _take = _raw[:_remain]
        self.data.extend(_take)
        self._n += len(_take)
        if len(_take) < len(_raw):
            raise OSError("injected half-write: truncated mid-write")
        return len(_take)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> "_HalfWriter":
        return self

    def __exit__(self, *_a: Any) -> None:
        self.close()


@contextlib.contextmanager
def inject_half_write(limit: int = 4) -> Iterator[_HalfWriter]:
    """⑤ 半写：返回一个写一半就断的假文件对象。"""
    _w = _HalfWriter(limit)
    try:
        yield _w
    finally:
        _w.close()


#: 五类原语注册表（供参数化用例遍历）
M49386_PRIMITIVES = ("delay", "exception", "cancel", "queue_full", "half_write")


def _self_check() -> dict:
    """自检：五类原语各跑一次，返回各自是否可用。"""
    _r: dict[str, Any] = {}
    with inject_delay(0.01) as _d:
        _t0 = time.time()
        _d["fn"]()
        _r["delay"] = round(time.time() - _t0, 3) >= 0.009
    _fn = None
    with inject_exception() as _f:
        _fn = _f
    try:
        _fn()
        _r["exception"] = False
    except RuntimeError as _e_self:  # noqa: BLE001
        _r["exception"] = True
        _r["exception_detail"] = f"{type(_e_self).__name__}: {_e_self}"
        sys.stderr.write(
            f"[fault_inject.self_check] exception 原语命中: {_e_self}\n")
    with inject_cancel() as _c:
        _r["cancel"] = (_c["cancelled"] is True and _c["fn"]() is None)
    with inject_queue_full(1) as _q:
        _r["queue_full"] = (_q["put"]("a") is True and _q["put"]("b") is False)
    with inject_half_write(4) as _w:
        try:
            _w.write(b"0123456789")
            _r["half_write"] = False
            _r["half_write_detail"] = "未按预期抛错"
        except OSError as _e_hw:  # noqa: BLE001
            _r["half_write"] = bytes(_w.data) == b"0123"
            _r["half_write_detail"] = f"{type(_e_hw).__name__}: {_e_hw}"
            sys.stderr.write(
                f"[fault_inject.self_check] half_write 原语命中: {_e_hw}\n")
    return _r


if __name__ == "__main__":
    print("[fault_inject] 自检：", _self_check())
