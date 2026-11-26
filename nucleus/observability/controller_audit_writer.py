# -*- coding: utf-8 -*-
"""★493.118 L-1：`controller_audit` 的**共享写笔**（模块级，不依赖任何器官实例）。

背景：`PulseController._write_audit` 把「构造 entry → 内存环形 → append-only 落盘 →
轮转 → 脱敏」全写在**实例方法**里，`PulseLegs` 拿不到；双腿 35 个拒绝出口只有
返回值与 DEBUG 日志，**0 条持久化审计**（洞鉴 20261123 §4.1 P1）。

本模块把这套逻辑抽成**模块级函数**，落点/schema/脱敏/轮转与 493.94 刀1 **逐字一致**：

| 项 | 口径（与 PulseController 一致） |
|---|---|
| 落点 | `data/monitor/controller_audit.log`（`config.CONTROLLER_PERMISSION.audit_log_path` 可覆盖） |
| schema | `timestamp / ts_iso / operation / target / result / detail / reason / source_organ / load_level`（**不改不删**；`extra` 只**追加**新键） |
| target 脱敏 | host/path 保留、**敏感 query 值**换 `<redacted>`；失败 ⇒ `scheme://host/<redact_failed>` |
| 用户名脱敏 | `Users/<x>` / `home/<x>` ⇒ `<user>` |
| 轮转 | 单文件 ≥ 4MB ⇒ `<path>.1`（只保 1 份） |
| 写失败 | 返回 `False` + 调 `on_fail(exc)`，**不抛**（调用方负责 WARN/计数） |

★红线：不新建第二个审计文件；不改 `PulseController._write_audit` 的行为；
`PulseLegs` 直接 `import` 本模块，**不依赖 Controller 实例**。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from nucleus._silent_except import silent_exc

#: 审计敏感 query 键（与 `PulseController.M49394_SENSITIVE_QUERY_KEYS` 逐字一致）
SENSITIVE_QUERY_KEYS = (
    "token", "key", "secret", "password", "passwd", "auth",
    "sign", "signature", "session", "code",
)
#: 单文件上限（与 `PulseController.M49394_AUDIT_MAX_BYTES` 一致）
AUDIT_MAX_BYTES = 4 * 1024 * 1024
#: 默认相对路径（与 `_m49394_audit_path` 的默认值一致）
DEFAULT_REL = "data/monitor/controller_audit.log"
#: 既有 schema 的九个字段（顺序固定，**不许改名/删**）
AUDIT_SCHEMA = ("timestamp", "ts_iso", "operation", "target", "result",
                "detail", "reason", "source_organ", "load_level")


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


# ========== 脱敏（与 PulseController 的两个 classmethod 逐字同义） ==========

def redact_url(url: str, sensitive_keys: tuple = SENSITIVE_QUERY_KEYS) -> str:
    """★493.94 口径：host/path **全留**、敏感 query **值**换 `<redacted>`。

    失败 ⇒ **保守**只保留到 host（`scheme://host/<redact_failed>`），宁可不定位也不漏 token。
    """
    try:
        _p = urlparse(str(url or ""))
        if not _p.query:
            return str(url or "")
        _pairs = parse_qsl(_p.query, keep_blank_values=True)
        _low = {str(k).lower() for k in (sensitive_keys or ())}
        _new = [(k, "<redacted>" if k.lower() in _low else v) for k, v in _pairs]
        return urlunparse(_p._replace(query=urlencode(_new, safe="<>")))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="controller_audit_writer::redact_url", level="debug")
        try:
            _p2 = urlparse(str(url or ""))
            return "%s://%s/<redact_failed>" % (_p2.scheme, _p2.netloc)
        except Exception as _e2:  # noqa: BLE001
            silent_exc(_e2, where="controller_audit_writer::redact_url.fallback",
                       level="debug")
            return "<redact_failed>"


def redact_user(text: str) -> str:
    """★493.96 刀7：路径用户名脱敏（`Users/<x>` / `home/<x>` ⇒ `<user>`）。"""
    try:
        _t = str(text or "")
        _t = re.sub(r"(?i)([\\/]Users[\\/])([^\\/\s\"']+)", r"\1<user>", _t)
        _t = re.sub(r"(/home/)([^/\s\"']+)", r"\1<user>", _t)
        return _t
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="controller_audit_writer::redact_user", level="warning")
        return str(text or "")


# ========== 落点 / 开关 / 轮转 ==========

#: 测试隔离钩子：非 None ⇒ `default_audit_path()` 直接返回它（**不改生产**）。
#  同 `utils/pulse_tracer._ISO_BASE_DIR` 的先例；活体恒为 None。
_PATH_OVERRIDE: str | None = None


def default_audit_path(permission_config: dict | None = None) -> str:
    """审计文件路径（`config.CONTROLLER_PERMISSION.audit_log_path` 优先）。"""
    try:
        if _PATH_OVERRIDE:
            return str(_PATH_OVERRIDE)
        _rel = (permission_config or {}).get("audit_log_path") or DEFAULT_REL
        if os.path.isabs(_rel):
            return _rel
        return os.path.join(_repo_root(), _rel)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="controller_audit_writer::default_audit_path",
                   level="debug")
        return os.path.join("data", "monitor", "controller_audit.log")


def audit_persist_on() -> bool:
    """落盘开关（`M49394_AUDIT_PERSIST_ENABLED`，默认 **True**）。"""
    try:
        import config as _c
        return bool(getattr(_c, "M49394_AUDIT_PERSIST_ENABLED", True))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="controller_audit_writer::audit_persist_on",
                   level="debug")
        return True


def rotate_if_needed(path: str, max_bytes: int | None = None) -> None:
    """单文件超上限 ⇒ 轮转到 `<path>.1`（只保 1 份历史）。"""
    try:
        if not os.path.isfile(path):
            return
        if os.path.getsize(path) < int(max_bytes or AUDIT_MAX_BYTES):
            return
        _bak = path + ".1"
        if os.path.isfile(_bak):
            os.remove(_bak)
        os.replace(path, _bak)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="controller_audit_writer::rotate_if_needed",
                   level="warning")


# ========== 核心写笔 ==========

def append_controller_audit(
    operation: str,
    target: str,
    result: str,
    detail: str = "",
    reason: str = "",
    source_organ: str = "",
    *,
    redact_url_fn: Callable[[str], str] | None = None,
    redact_user_fn: Callable[[str], str] | None = None,
    load_level: str = "",
    audit_log: list | None = None,
    audit_lock: Any = None,
    persist_on: bool | None = None,
    path: str | None = None,
    rotate_fn: Callable[[str], None] | None = None,
    on_fail: Callable[[BaseException], None] | None = None,
    extra: dict | None = None,
) -> bool:
    """写一条审计（**内存环形可选 + append-only 落盘**）。

    Args:
        operation/target/result/detail/reason/source_organ: 九个既有字段的业务值。
        redact_url_fn/redact_user_fn: 自定义脱敏（`PulseController` 传自己的实例方法，
            **保证行为零变化**）；``None`` ⇒ 用本模块内置实现（双腿侧）。
        load_level: 负载等级串；``None``/空串按 `""` 写（调用方自行取）。
        audit_log/audit_lock: 内存环形（`PulseController` 传自己的 `_audit_log`）；
            双腿不传 ⇒ 只落盘，不占内存。
        persist_on: 是否落盘；``None`` ⇒ 读 `audit_persist_on()`。
        path: 审计文件路径；``None`` ⇒ `default_audit_path()`。
        rotate_fn: 自定义轮转；``None`` ⇒ 内置 `rotate_if_needed`。
        on_fail: 落盘失败回调（**不抛**，由调用方 WARN/计数）。
        extra: 追加字段（`reason_class` / `direction_hash` / `queue_depth` /
            `priority` 等）；**只追加，不改既有九字段**。

    Returns:
        bool：落盘是否成功（`persist_on=False` 时恒 ``True``——"没要求落盘"不算失败）。
    """
    _rurl = redact_url_fn or redact_url
    _ruser = redact_user_fn or redact_user
    _target_red = _rurl(str(target or ""))
    _target_red = _ruser(_target_red)
    entry: dict[str, Any] = {
        "timestamp": time.time(),
        "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "operation": operation,
        "target": _target_red,
        "result": result,
        "detail": _ruser(str(detail or ""))[:500],
        "reason": str(reason or "")[:300],
        "source_organ": str(source_organ or ""),
        "load_level": str(load_level or ""),
    }
    if extra:
        # ★只追加：既有九字段的名字/顺序/取值口径一律不动
        for _k, _v in extra.items():
            if _k not in entry:
                entry[_k] = _v

    # ① 内存环形（保留原语义：500 截断到 250）；双腿不传 ⇒ 跳过
    if audit_log is not None:
        try:
            if audit_lock is not None:
                with audit_lock:
                    audit_log.append(entry)
                    if len(audit_log) > 500:
                        del audit_log[:-250]
            else:
                audit_log.append(entry)
                if len(audit_log) > 500:
                    del audit_log[:-250]
        except Exception as _e_mem:  # noqa: BLE001
            silent_exc(_e_mem, where="controller_audit_writer::append.memory",
                       level="debug")

    # ② 落盘（失败降级不静默：回调，不抛）
    if persist_on is None:
        persist_on = audit_persist_on()
    if not persist_on:
        return True
    _p = path or default_audit_path()
    try:
        os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
        if rotate_fn is not None:
            rotate_fn(_p)
        else:
            rotate_if_needed(_p)
        with open(_p, "a", encoding="utf-8", errors="replace") as _f:
            _f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return True
    except (OSError, ValueError) as _e:  # noqa: BLE001
        # 含 `ValueError`：路径里有 `\x00` 等非法字符时 `open/makedirs` 抛它，
        #   同样属"落盘失败"，必须走降级而不是把异常抛给抓取主流程。
        if on_fail is not None:
            try:
                on_fail(_e)
            except Exception as _e_cb:  # noqa: BLE001
                silent_exc(_e_cb, where="controller_audit_writer::append.on_fail",
                           level="debug")
        else:
            silent_exc(_e, where="controller_audit_writer::append.persist",
                       level="warning")
        return False


# ========== ★493.118 L-2：拒绝审计采样/聚合器 ==========
#  目的：容量类（busy/load/cooldown）与网络类（timeout/conn/http）高频拒绝不能刷爆审计文件。
#  策略（任务书 §三）：
#    · capacity / network ⇒ **每 60s 每键最多 1 条**，放行时附 `aggregated_count`
#    · queue / security / exception ⇒ **全量 1:1**（不采样）
#    · quality ⇒ 全量（任务书允许 1/10，选保守的全量）
_AGG_CLASSES = ("capacity", "network")
_FULL_CLASSES = ("queue", "security", "exception", "quality")
_AGG_EVERY_SEC = 60.0

_SAMPLE_LOCK = threading.Lock()
_LAST_EMIT: dict[tuple, float] = {}
_SUPPRESSED: dict[tuple, int] = {}


def should_emit_audit(reason_class: str, key: str = "",
                      now: float | None = None) -> tuple[bool, int]:
    """采样判定：``(是否放行, 上次放行后已聚合的条数)``。

    · `capacity` / `network`：同键 60s 内只放行 1 条；其余计数累积，放行时随
      ``aggregated_count`` 一并写出（**不丢信息**，只是压缩成一行+计数）；
    · `queue` / `security` / `exception` / `quality`：**恒放行**（1:1）。
    """
    _cls = str(reason_class or "").strip().lower()
    if _cls not in _AGG_CLASSES:
        return True, 0
    _now = float(now if now is not None else time.time())
    _k = (_cls, str(key or ""))
    with _SAMPLE_LOCK:
        _last = float(_LAST_EMIT.get(_k, 0.0))
        if _now - _last >= _AGG_EVERY_SEC:
            _LAST_EMIT[_k] = _now
            return True, int(_SUPPRESSED.pop(_k, 0))
        _SUPPRESSED[_k] = int(_SUPPRESSED.get(_k, 0)) + 1
        return False, 0


def reset_sampler_for_tests() -> None:
    """单测用清空采样状态（不动活体）。"""
    with _SAMPLE_LOCK:
        _LAST_EMIT.clear()
        _SUPPRESSED.clear()


def sampler_stats() -> dict:
    """采样器只读快照（供自测/诊断）。"""
    with _SAMPLE_LOCK:
        return {"keys": len(_LAST_EMIT),
                "suppressed": {("%s|%s" % _k): _v for _k, _v in _SUPPRESSED.items()}}
