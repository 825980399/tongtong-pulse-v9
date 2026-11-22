#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.96 刀6（H2S-10）：sidecar 子进程 stdout/stderr 的**有界采集**。

## 要解决什么

`encoder_sidecar` / `sensory_bridge` 这类子进程用 `stdout=subprocess.PIPE`，
**握手读一行之后就再也不读了**。后果有两个：

1. **管道写满 ⇒ 子进程阻塞**（Windows 管道默认 4–64KB，一次异常回溯就能写满）；
2. **崩溃时看不到栈**——stderr 虽然有落盘，但 stdout 里的诊断信息**永久丢失**。

## 做法

`start_drain(pipe, name, log_path, max_bytes)` 起一个 daemon 线程，持续读
`pipe` 并**追加到有界文件**：

- 单次写 ≤ 4KB（防爆）；
- 文件超 `max_bytes` 时轮转到 `<path>.1`（**只保 1 份历史**）；
- 线程异常**绝不抛出**（它是观测设施，不能反噬主流程）；
- 读到的行数/字节数记在 `get_drain_stats()`，供 health 查。

## 红线

- **不改子进程协议**（握手仍是 stdout 第一行；drain 从**第二行**开始消费）；
- **不改子进程命令行/环境**（不引入任何测试钩子）；
- 默认开（`ENABLE_M49396_SUBPROCESS_DRAIN=True`），关 ⇒ `start_drain` 直接返回 `None`
  （调用方保持原状，等价于改前）。
"""
from __future__ import annotations

import io
import logging
import os
import threading
import time

_LOGGER = logging.getLogger("pulse").getChild(__name__)

#: 单次写盘上限（字节）
_CHUNK_MAX = 4096
#: 默认轮转阈值
_DEFAULT_MAX_BYTES = 1024 * 1024

_STATS: dict[str, dict] = {}
_LOCK = threading.RLock()
_LIVE: dict[str, threading.Thread] = {}


def drain_enabled() -> bool:
    """★493.96 刀6：采集开关（默认 True；False ⇒ `start_drain` 返回 None）。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M49396_SUBPROCESS_DRAIN", True))
    except Exception as _e:  # noqa: BLE001
        # 本模块要在 `_silent_except` 尚未可用时也能工作 ⇒ 用标准 logging，
        # **不用 try/except 包 silent_exc**（那会又造一个静默点）。
        try:
            from nucleus._silent_except import silent_exc as _se
            _se(_e, where="subprocess_drain::drain_enabled", level="debug")
        except ImportError as _e_imp:
            _LOGGER.debug("silent_exc 不可用（%s），drain 默认按开处理", _e_imp)
        return True


def _rotate_if_needed(path: str, max_bytes: int) -> None:
    """文件超上限 ⇒ 轮转到 `<path>.1`（只保 1 份历史）。"""
    try:
        if not os.path.isfile(path):
            return
        if os.path.getsize(path) < max_bytes:
            return
        _bak = path + ".1"
        if os.path.isfile(_bak):
            os.remove(_bak)
        os.replace(path, _bak)
    except OSError as _e:
        _LOGGER.debug("drain 轮转失败 %s: %s", path, _e)


def _write_bounded(path: str, text: str, max_bytes: int) -> None:
    """有界追加（单次 ≤4KB；写前检查轮转）。"""
    try:
        _dir = os.path.dirname(os.path.abspath(path))
        if _dir and not os.path.isdir(_dir):
            os.makedirs(_dir, exist_ok=True)
        _rotate_if_needed(path, max_bytes)
        with io.open(path, "a", encoding="utf-8", errors="replace") as _f:
            _f.write(text[:_CHUNK_MAX])
    except OSError as _e:
        _LOGGER.debug("drain 写盘失败 %s: %s", path, _e)


def start_drain(pipe, name: str, log_path: str,
                max_bytes: int = _DEFAULT_MAX_BYTES,
                first_line_consumed: bool = False):
    """★493.96 刀6：为子进程的 `stdout`/`stderr` 管道起有界 drain 线程。

    参数：
      · `pipe`：`subprocess.PIPE` 对应的 file object（可为 None）；
      · `name`：统计用的名字（`encoder.stdout` / `sensory.stderr`）；
      · `log_path`：追加落到哪个文件；
      · `first_line_consumed`：**握手已读过第一行**时传 True
        （本函数不会再读第一行，只消费后续内容）。

    返回线程对象；开关关 / pipe 为 None ⇒ 返回 None（调用方保持原状）。
    """
    if pipe is None or not drain_enabled():
        return None
    if not log_path:
        return None

    with _LOCK:
        if name in _LIVE and _LIVE[name].is_alive():
            return _LIVE[name]
        _STATS.setdefault(name, {"lines": 0, "bytes": 0, "errors": 0})
        _st = _STATS[name]

    def _loop() -> None:
        _hdr = f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {name} =====\n"
        _write_bounded(log_path, _hdr, max_bytes)
        while True:
            try:
                _line = pipe.readline()
            except (OSError, ValueError) as _e_rd:
                # 管道已关（子进程退出）——**正常结束路径**，但留一条 debug
                # 便于区分「正常关闭」与「读失败」（不静默）。
                _LOGGER.debug("drain %s 读管道结束: %s: %s",
                              name, type(_e_rd).__name__, _e_rd)
                break
            if not _line:
                break
            try:
                with _LOCK:
                    _st["lines"] = int(_st["lines"]) + 1
                    _st["bytes"] = int(_st["bytes"]) + len(_line)
                _write_bounded(log_path, _line, max_bytes)
            except Exception as _e:  # noqa: BLE001
                with _LOCK:
                    _st["errors"] = int(_st["errors"]) + 1
                _LOGGER.debug("drain 消费异常 %s: %s", name, _e)

    try:
        _t = threading.Thread(target=_loop, name=f"drain-{name}", daemon=True)
        _t.start()
        with _LOCK:
            _LIVE[name] = _t
        _LOGGER.debug("[493.96 刀6] drain 已启动 %s → %s", name, log_path)
        return _t
    except Exception as _e:  # noqa: BLE001
        _LOGGER.warning("[493.96 刀6] drain 启动失败 %s: %s", name, _e)
        return None


def get_drain_stats() -> dict:
    """★493.96 刀6：采集统计（供 health / 诊断读）。"""
    with _LOCK:
        return {
            "enabled": drain_enabled(),
            "chunk_max_bytes": _CHUNK_MAX,
            "default_max_bytes": _DEFAULT_MAX_BYTES,
            "pipes": {k: dict(v) for k, v in _STATS.items()},
            "live": [k for k, t in _LIVE.items() if t.is_alive()],
            "note": "只采 stdout/stderr 的**后续内容**；握手第一行仍由调用方读",
        }


def reset_for_tests() -> None:
    """单测用清空（不动活体状态）。"""
    with _LOCK:
        _STATS.clear()
        _LIVE.clear()
