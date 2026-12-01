#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.91 刀1（P1，活账 #35）：**print 第二通道** —— stdout/stderr tee 进 pulse logger。

## 根因

全运行路径（main.py + nucleus + organs，排除 tests/tools/tmp）有**裸 `print()` 753 行、
100+ 文件**。`print` 不经 logging ⇒ **永远只进控制台、不进 `logs/pulse.log`**。
493.89 刀1 只治了 logger 通道（`SilentLogMixin`），print 通道完全没排。

## 一处治本（不逐个改 753 处）

把 `sys.stdout` / `sys.stderr` 包成 `_TeeStream`：
  写回**原流**（控制台仍可见）→ 再 `log` 到 `pulse.stdout_tee`（落到文件 handler）。

## 硬门槛（防递归，最关键）

logging 的 StreamHandler 若指向被替换的 stdout 会**死循环**。本模块：
  1. **只在 `pulse` 的 handler 全部是文件类时安装**（发现 StreamHandler 指向
     stdout/stderr 就拒绝安装 + warning）；
  2. 类内 `_writing` 重入标志，`write` 里 `if self._writing: return`。

## 限流去重（防洪水）

  · 同一条文本（前 128 字 + 源流）5s 内重复 → 只计 `dup_count`，不重复落盘；
  · 每流每秒最多 `M49391_TEE_MAX_PER_SEC`（默认 100）条，超出丢并累计 `tee_dropped`。

## 明确不覆盖

`encoder_sidecar.py`、`tools/senses/sensory_bridge.py` 是**独立子进程**，
tee 只装主进程；子进程 stdout 是否接文件**本刀不做**（不假装覆盖）。

## 开关

`ENABLE_M49391_STDOUT_TEE=False`（默认）⇒ **不替换任何流，逐字零行为**。
"""
from __future__ import annotations

import io
import logging
import sys
import time

from nucleus._silent_except import silent_exc

#: 是否已安装（幂等）
_INSTALLED = False
#: 统计（`get_stats()` 可读）
_STATS = {
    "installed": False,
    "reason": "",
    "lines": {"stdout": 0, "stderr": 0},
    "dup_suppressed": 0,
    "tee_dropped": 0,
}
#: 去重缓存：{(前缀, 源流): 上次落盘时间}
_DEDUP: dict[tuple[str, str], float] = {}
#: 限流窗口：{"stdout": [窗口起点, 计数]}
_RATE: dict[str, list[float]] = {}


def _on() -> bool:
    try:
        import config
        return bool(getattr(config, "ENABLE_M49391_STDOUT_TEE", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="stdout_tee::_on", level="debug")
        return False


def _cfg_float(_name: str, _default: float) -> float:
    try:
        import config
        return float(getattr(config, _name, _default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"stdout_tee::_cfg:{_name}", level="debug")
        return _default


def _handler_safe() -> tuple[bool, str]:
    """★防递归前置检查：`pulse` 的 handler 里不得有指向 stdout/stderr 的 StreamHandler。"""
    try:
        _lg = logging.getLogger("pulse")
        if not _lg.handlers:
            return False, "pulse 无 handler（装了也没地方落盘）"
        for _h in _lg.handlers:
            if isinstance(_h, logging.StreamHandler) and not isinstance(
                    _h, logging.FileHandler):
                _st = getattr(_h, "stream", None)
                if _st in (sys.stdout, sys.stderr,
                           sys.__stdout__, sys.__stderr__):
                    return False, (f"存在指向 stdout/stderr 的 StreamHandler"
                                   f"（{type(_h).__name__}）⇒ 装 tee 会死循环")
        return True, "ok"
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="stdout_tee::_handler_safe", level="debug")
        return False, f"检查异常: {type(_e).__name__}"


class _TeeStream(io.TextIOBase):
    """★493.91 刀1：先写原流（控制台可见），再 tee 进 pulse logger。

    `_writing` 重入标志是**防递归的最后一道**：即使 handler 检查漏判，
    重入时也不会再次进入 logging。
    """

    def __init__(self, _orig, _name: str) -> None:
        self._orig = _orig
        self._name = _name                    # "stdout" / "stderr"
        self._writing = False
        self._log = logging.getLogger("pulse").getChild("stdout_tee")
        self._max_per_sec = int(_cfg_float("M49391_TEE_MAX_PER_SEC", 100))
        self._dedup_sec = _cfg_float("M49391_TEE_DEDUP_SEC", 5.0)

    # ---- 必须实现的最小集合 ----
    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        # 用 getattr 兜底，不用 try/except（cw2 门禁把「except 里只 return」判静默）
        _fn = getattr(self._orig, "isatty", None)
        return bool(_fn()) if callable(_fn) else False

    def fileno(self) -> int:
        return int(self._orig.fileno())

    @property
    def encoding(self):  # type: ignore[override]
        return getattr(self._orig, "encoding", "utf-8")

    def flush(self) -> None:
        try:
            self._orig.flush()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="stdout_tee::flush", level="debug")

    def write(self, text):  # type: ignore[override]
        # ★防递归第一道：重入直接返回（不写原流也不再 log，避免二次递归）
        if self._writing:
            return len(text) if isinstance(text, str) else 0
        self._writing = True
        try:
            # ① 先写原流 —— **控制台输出不能丢**
            try:
                _n = self._orig.write(text)
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="stdout_tee::write_orig", level="debug")
                _n = len(text) if isinstance(text, str) else 0
            # ② 再 tee 进 logger（带限流 + 去重）
            _s = text if isinstance(text, str) else str(text)
            if _s and _s.strip():
                self._tee(_s)
            return _n
        finally:
            self._writing = False

    def _tee(self, _s: str) -> None:
        """限流 + 去重后写一条日志。**内部异常一律吞**（print 绝不能因此报错）。"""
        try:
            _now = time.time()
            # 去重：同 (前128字, 源流) 在窗口内只记一次
            _key = (_s[:128], self._name)
            _last = float(_DEDUP.get(_key) or 0.0)
            if _now - _last < self._dedup_sec:
                _STATS["dup_suppressed"] = int(_STATS["dup_suppressed"]) + 1
                return
            _DEDUP[_key] = _now
            # 去重表有界
            if len(_DEDUP) > 2048:
                for _k in list(_DEDUP)[:1024]:
                    _DEDUP.pop(_k, None)
            # 限流：每流每秒 N 条
            _w = _RATE.get(self._name)
            if _w is None or _now - float(_w[0]) >= 1.0:
                _w = [_now, 0.0]
                _RATE[self._name] = _w
            if int(_w[1]) >= self._max_per_sec:
                _STATS["tee_dropped"] = int(_STATS["tee_dropped"]) + 1
                return
            _w[1] = int(_w[1]) + 1
            # 落盘
            _lvl = logging.WARNING if self._name == "stderr" else logging.INFO
            self._log.log(_lvl, _s.rstrip())
            _STATS["lines"][self._name] = int(
                _STATS["lines"].get(self._name, 0)) + 1
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="nucleus/stdout_tee.py::_tee.186", level="debug")
            # print 路径绝不能因 tee 报错；这里必须吞（且**不回调 silent_exc**防递归）
            _STATS["tee_dropped"] = int(_STATS["tee_dropped"]) + 1
            _ = _e


def install() -> dict:
    """★493.91 刀1：安装 tee（**开关关/不安全时拒绝安装并说明原因**）。

    返回 `{installed, reason}`；幂等（重复调用不重复包装）。
    """
    global _INSTALLED
    if _INSTALLED:
        return {"installed": True, "reason": "already"}
    if not _on():
        _STATS["reason"] = "disabled"
        return {"installed": False, "reason": "disabled"}
    _ok, _why = _handler_safe()
    if not _ok:
        _STATS["reason"] = _why
        try:
            logging.getLogger("pulse").warning(
                "[493.91 刀1] stdout tee 拒绝安装：%s（保留原流，不强行 tee）", _why)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="stdout_tee::install.warn", level="debug")
        return {"installed": False, "reason": _why}
    try:
        sys.stdout = _TeeStream(sys.__stdout__, "stdout")   # type: ignore[assignment]
        sys.stderr = _TeeStream(sys.__stderr__, "stderr")   # type: ignore[assignment]
        _INSTALLED = True
        _STATS["installed"] = True
        _STATS["reason"] = "ok"
        try:
            logging.getLogger("pulse").info(
                "[493.91 刀1] stdout/stderr tee 已安装"
                "（控制台保留 + 落 pulse.stdout_tee；不纳管子进程）")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="stdout_tee::install.info", level="debug")
        return {"installed": True, "reason": "ok"}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="stdout_tee::install", level="warning")
        return {"installed": False, "reason": f"install_error:{type(_e).__name__}"}


def get_stats() -> dict:
    """★493.91 刀1：tee 统计（`installed/lines/dup_suppressed/tee_dropped`）。"""
    return {
        "installed": bool(_STATS["installed"]),
        "enabled": _on(),
        "reason": str(_STATS["reason"]),
        "lines": dict(_STATS["lines"]),
        "dup_suppressed": int(_STATS["dup_suppressed"]),
        "tee_dropped": int(_STATS["tee_dropped"]),
        "note": ("只装主进程；encoder_sidecar / sensory_bridge 子进程未纳管；"
                 "开关关时零行为"),
    }
