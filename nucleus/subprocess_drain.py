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
import re
import threading
import time

_LOGGER = logging.getLogger("pulse").getChild(__name__)

#: 单次写盘上限（字节）
_CHUNK_MAX = 4096
#: 默认轮转阈值
_DEFAULT_MAX_BYTES = 1024 * 1024

# ===== ★493.112 刀1（H2S-10 前置②③④）：落盘前脱敏 + 每秒限流 + dropped/redacted =====
#  493.96 刀6 只做到「有界」（单次 ≤4KB + 轮转），洞鉴 §4.9 的四条前置里
#  ②脱敏 / ③限流去重 / ④dropped 计数 三条没做 —— 本段补齐。
#: 四条脱敏规则（保留键名，抹值）。顺序有意义：先抹 query 值，再抹密钥形态。
_REDACT_RULES = (
    # URL query 值（保留键名，抹值）
    (re.compile(r"([?&][A-Za-z0-9_\-]+)=([^&\s\"<>]+)"), r"\1=***"),
    # sk- 密钥
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    # Bearer token
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.I), r"\1***"),
    # Windows 盘符用户名路径
    (re.compile(r"([A-Za-z]:\\Users\\)([^\\\s\"<>]+)", re.I), r"\1***"),
)


def _m493112_cfg(name: str, default):
    """★493.112 刀1：读本批配置（读不到就默认，**不抛**）。"""
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        _LOGGER.debug("读 config.%s 失败（用默认 %r）: %s: %s",
                      name, default, type(_e).__name__, _e)
        return default


def redact_on() -> bool:
    """★493.112 刀1：脱敏开关（`M493112_DRAIN_REDACT`，默认 **True**）。"""
    return bool(_m493112_cfg("M493112_DRAIN_REDACT", True))


def max_lines_per_sec() -> int:
    """★493.112 刀1：每秒落盘上限（`M493112_DRAIN_MAX_PER_SEC`，默认 **200**；<=0 不限）。"""
    try:
        return int(_m493112_cfg("M493112_DRAIN_MAX_PER_SEC", 200))
    except (TypeError, ValueError) as _e:  # noqa: BLE001
        _LOGGER.debug("M493112_DRAIN_MAX_PER_SEC 非法（用 200）: %s", _e)
        return 200


def redact_line(text: str) -> tuple[str, int]:
    """★493.112 刀1：落盘前脱敏，返回 ``(脱敏后文本, 命中条数)``。

    ★493.128 刀5：**任何异常 ⇒ 返回脱敏占位符且命中 1**（绝不回退原文；失败算作一次丢弃）。
    """
    _raw = str(text or "")
    _s = _raw
    _n = 0
    try:
        for _pat, _rep in _REDACT_RULES:
            _s, _c = _pat.subn(_rep, _s)
            _n += int(_c)
    except Exception as _e:  # noqa: BLE001
        # ★493.128 刀5：脱敏失败绝不回退原文；宁丢内容不泄敏感
        _LOGGER.warning("drain 脱敏失败（已丢弃原行，不回退原文）: %s: %s",
                        type(_e).__name__, _e)
        _bump_redact_error()
        return "[REDACTED:redact_error]", 1
    return _s, _n


# ★493.128 刀5：脱敏失败累计次数（供 health/测试读取）
_REDACT_ERROR_COUNT = 0


def _bump_redact_error() -> None:
    global _REDACT_ERROR_COUNT
    _REDACT_ERROR_COUNT += 1


def get_redact_error_count() -> int:
    """★493.128 刀5：脱敏失败累计次数（供 health/测试读取）。"""
    return _REDACT_ERROR_COUNT


# ★493.129 P1-30：drain 写盘失败累计次数
_DRAIN_WRITE_ERR = 0


def _bump_drain_write_error() -> None:
    global _DRAIN_WRITE_ERR
    _DRAIN_WRITE_ERR += 1


def get_drain_write_error_count() -> int:
    """★493.129 P1-30：drain 写盘失败累计次数（供 health/测试读取）。"""
    return _DRAIN_WRITE_ERR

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
        # ★493.129 P1-30：写盘失败升 warning + 计数（原先 debug，日志丢了没人知道）
        _LOGGER.warning("drain 写盘失败 %s: %s", path, _e)
        _bump_drain_write_error()


def start_drain(pipe, name: str, log_path: str,
                max_bytes: int = _DEFAULT_MAX_BYTES):
    """★493.96 刀6：为子进程的 `stdout`/`stderr` 管道起有界 drain 线程。

    参数：
      · `pipe`：`subprocess.PIPE` 对应的 file object（可为 None）；
      · `name`：统计用的名字（`encoder.stdout` / `sensory.stderr`）；
      · `log_path`：追加落到哪个文件。

    ★493.114 刀5（B 方案）：**只采握手之后的内容，不做首行跳过**（调用方自行保证）。
      原「首行跳过」参数在 493.96 实现里**从未被使用**（`_loop` 直接 `readline()`），
      是纯语义债；全仓唯一调用点行为已正确 ⇒ 直接删参数，
      比"落实逻辑 + 双改调用方"风险小。

    返回线程对象；开关关 / pipe 为 None ⇒ 返回 None（调用方保持原状）。
    """
    if pipe is None or not drain_enabled():
        return None
    if not log_path:
        return None

    with _LOCK:
        if name in _LIVE and _LIVE[name].is_alive():
            return _LIVE[name]
        _STATS.setdefault(name, {"lines": 0, "bytes": 0, "errors": 0,
                                 "dropped": 0, "redacted": 0})
        _st = _STATS[name]
        # ★493.112 刀1③：兼容本批之前建好的旧 stats 字典
        _st.setdefault("dropped", 0)
        _st.setdefault("redacted", 0)

    def _loop() -> None:
        # ★493.112 刀1②：秒级限流窗口（局部变量 ⇒ 每管道独立）
        _sec_epoch = -1
        _sec_count = 0
        _last_warn_ts = 0.0
        _hdr = f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {name} =====\n"
        # 头行也过一遍脱敏（只有时间戳与管道名，保险起见；不加 lines/bytes）
        if redact_on():
            _hdr_out, _n_hdr = redact_line(_hdr)
            if _n_hdr:
                with _LOCK:
                    _st["redacted"] = int(_st.get("redacted", 0)) + _n_hdr
                _hdr = _hdr_out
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
                # ★493.112 刀1②：**每秒限流**——超出上限的行丢弃（不写盘），
                #   `dropped+1`；每 60s 最多一条 WARNING（不刷屏）。
                _now_s = int(time.time())
                if _now_s != _sec_epoch:
                    _sec_epoch = _now_s
                    _sec_count = 0
                _sec_count += 1
                _cap = max_lines_per_sec()
                if _cap > 0 and _sec_count > _cap:
                    with _LOCK:
                        _st["dropped"] = int(_st.get("dropped", 0)) + 1
                        _dropped_total = int(_st["dropped"])
                    _now_f = time.time()
                    if _now_f - _last_warn_ts >= 60.0:
                        _last_warn_ts = _now_f
                        _LOGGER.warning(
                            "drain %s 限流丢弃累计 %d 行（上限 %d 行/秒）",
                            name, _dropped_total, _cap)
                    continue
                # ★493.112 刀1①：**落盘前脱敏**（命中条数按「条」累加，不按行）
                _out_line = _line
                if redact_on():
                    _out_line, _n_red = redact_line(_line)
                    if _n_red:
                        with _LOCK:
                            _st["redacted"] = int(_st.get("redacted", 0)) + _n_red
                with _LOCK:
                    _st["lines"] = int(_st["lines"]) + 1
                    _st["bytes"] = int(_st["bytes"]) + len(_line)
                _write_bounded(log_path, _out_line, max_bytes)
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
    """★493.96 刀6：采集统计（供 health / 诊断读）。

    ★493.112 刀1③：`pipes[*]` 保证含 `dropped` / `redacted`
    （旧 stats 字典也补 0，**不改 `lines/bytes/errors` 三个既有字段名**）。
    """
    with _LOCK:
        return {
            "enabled": drain_enabled(),
            "chunk_max_bytes": _CHUNK_MAX,
            "default_max_bytes": _DEFAULT_MAX_BYTES,
            "redact": {"enabled": redact_on(),
                       "max_per_sec": max_lines_per_sec()},
            "pipes": {k: {"dropped": 0, "redacted": 0, **dict(v)}
                      for k, v in _STATS.items()},
            "live": [k for k, t in _LIVE.items() if t.is_alive()],
            "note": "只采 stdout/stderr 的**后续内容**；握手第一行仍由调用方读",
        }


def reset_for_tests() -> None:
    """单测用清空（不动活体状态）。"""
    with _LOCK:
        _STATS.clear()
        _LIVE.clear()
