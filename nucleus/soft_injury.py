#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.88 刀10/11（G3）：**软伤队列**（默认关闭；只采集/聚合/分流，**不自动修复**）。

## 四类定义（任务书）

| 类 | 判据 | 去向 |
|---|---|---|
| `soft_observe` | 单次异常/丢弃，无用户可见影响（一次 429/超时/队列 drop） | 记录观察 30min |
| `soft_recoverable` | 失败后已自动回退恢复（换道成功/池降级恢复） | 记录 recovered |
| `soft_degraded` | 持续 >5min 降级但主流程可用 | 记录 degraded |
| `hard_fault` | 进程/心跳/状态/权限/磁盘不可用 | **不进软伤队列**，走 `PulseEmergencyHandler`/`system.alarm` |

## 状态机（刀11）

`1 次 → observing`；`15min 内 ≥3 次 → degraded`；`30min 无新增 → recovered`；
`有 hard_ref → escalated + system.alarm`；`24h 未恢复 → 保留 degraded`（不自动改代码）。

## 红线

- `ENABLE_M49388_SOFT_INJURY=False` 默认 ⇒ **零写入零行为**；
- **不自动重启器官、不改代码**；动作只允许既有安全动作（换道/降级/禁渠道）；
- `hard_fault` **先分流**，绝不写进软伤队列（否则会把真故障当噪音）。

schema：`49388.soft_injury.v1`
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from typing import Any

from nucleus._env import is_test_env
from nucleus._silent_except import silent_exc

SCHEMA = "49388.soft_injury.v1"
_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROWS = os.path.join(_BASE, "data", "monitor", "soft_injuries.jsonl")
_STATE = os.path.join(_BASE, "data", "monitor", "soft_injury_state.json")
_DEFAULT_ROWS = _ROWS
_DEFAULT_STATE = _STATE


def _m49476_test_iso_dir() -> str:
    _d = os.path.join(tempfile.gettempdir(), f"pulse_test_monitor_{os.getpid()}")
    os.makedirs(_d, exist_ok=True)
    return _d


def _rows_path() -> str:
    """测试环境（含活体进程运行时 pytest）默认写口重定向到 tmp；显式 monkeypatch 的路径保留。"""
    try:
        if is_test_env() and os.path.abspath(_ROWS) == os.path.abspath(_DEFAULT_ROWS):
            return os.path.join(_m49476_test_iso_dir(), "soft_injuries.jsonl")
    except Exception as _e_iso:  # noqa: BLE001
        silent_exc(_e_iso, where="soft_injury._rows_path.iso", level="debug")
    return _ROWS


def _state_path() -> str:
    try:
        if is_test_env() and os.path.abspath(_STATE) == os.path.abspath(_DEFAULT_STATE):
            return os.path.join(_m49476_test_iso_dir(), "soft_injury_state.json")
    except Exception as _e_iso:  # noqa: BLE001
        silent_exc(_e_iso, where="soft_injury._state_path.iso", level="debug")
    return _STATE
_RETAIN = 500
_TTL_SEC = 7 * 86400

#: 硬故障关键词（命中 ⇒ 不进软伤）
_HARD_PAT = ("process_exit", "heartbeat_gap", "readonly", "disk_full",
             "organ_failure", "unreachable", "permission_denied", "EACCES")

#: 状态阈值
_OBSERVE_1 = 1
_DEGRADED_N = 3
_DEGRADED_WINDOW = 15 * 60.0
_RECOVER_IDLE = 30 * 60.0
_HARD_ESCALATE_24H = 24 * 3600.0


def _on() -> bool:
    try:
        import config
        return bool(getattr(config, "ENABLE_M49388_SOFT_INJURY", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="soft_injury::_on", level="debug")
        return False


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sig(_source: str, _class: str, _evidence: str) -> str:
    _b = f"{_source}|{_class}|{str(_evidence)[:80]}"
    return hashlib.sha1(_b.encode("utf-8")).hexdigest()[:16]


def is_hard_fault(_evidence: str, _class: str = "") -> tuple[bool, str]:
    """★493.88 刀11：**硬故障分流**（先跑这个，命中就不写软伤）。"""
    _e = f"{_class} {_evidence}".lower()
    for _k in _HARD_PAT:
        if _k.lower() in _e:
            return True, _k
    if str(_class) == "hard_fault":
        return True, "explicit_hard_fault"
    return False, ""


def note_soft(_source: str, _class: str = "soft_observe",
              _evidence: str = "", _action: str = "",
              _hard_ref: str = "", _now: float | None = None) -> dict:
    """★493.88 刀10/11：记录一次软伤（**关闭开关时零写入零行为**）。

    返回 `{recorded, sig, state, escalated, reason}`。
    """
    if not _on():
        return {"recorded": False, "reason": "disabled"}
    _now = time.time() if _now is None else float(_now)
    _hard, _why = is_hard_fault(_evidence, _class)
    if _hard:
        # 硬故障：**不进软伤队列**，交既有告警通道（本模块不直接 emit，只回报）
        return {"recorded": False, "reason": f"hard_fault({_why})",
                "escalated": True, "hard_ref": _why}
    _cls = str(_class or "soft_observe")
    if _cls not in ("soft_observe", "soft_recoverable", "soft_degraded"):
        _cls = "soft_observe"
    _s = _sig(_source, _cls, _evidence)
    _st = _load_state()
    _item = _st.get(_s) or {
        "id": f"si_{_s}", "signature": _s, "proc_gen": "",
        "source": str(_source), "class": _cls, "severity": "low",
        "state": "observing", "count": 0, "first_seen": _now,
        "last_seen": _now, "evidence": str(_evidence)[:200],
        "action": "", "hard_ref": str(_hard_ref), "note": "",
    }
    _item["count"] = int(_item.get("count") or 0) + 1
    _item["last_seen"] = _now
    if _evidence:
        _item["evidence"] = str(_evidence)[:200]
    if _action:
        _item["action"] = str(_action)[:120]
    # 状态机
    _recent = (_now - float(_item.get("first_seen") or _now)) <= _DEGRADED_WINDOW
    if _item["count"] >= _DEGRADED_N and _recent:
        _item["state"] = "degraded"
        _item["severity"] = "high" if _item["count"] >= _DEGRADED_N * 2 else "medium"
    elif _cls == "soft_recoverable":
        _item["state"] = "recovered"
    else:
        _item["state"] = "observing"
    _st[_s] = _item
    _save_state(_st)
    _append(_item)
    return {"recorded": True, "sig": _s, "state": _item["state"],
            "count": _item["count"], "escalated": False}


def sweep(_now: float | None = None) -> dict:
    """★493.88 刀11：批量收敛（30min 无新增 → recovered；24h 未恢复保留 degraded）。"""
    if not _on():
        return {"updated": 0, "reason": "disabled"}
    _now = time.time() if _now is None else float(_now)
    _st = _load_state()
    _n = 0
    for _k, _v in list(_st.items()):
        _last = float(_v.get("last_seen") or 0)
        if _v.get("state") == "degraded" and (_now - _last) > _RECOVER_IDLE:
            _v["state"] = "recovered"
            _v["note"] = "30min 无新增，自动收敛"
            _n += 1
        # 硬故障引用 ⇒ escalated（但本模块不发告警，只标状态供上层读）
        if _v.get("hard_ref") and _v.get("state") != "escalated":
            _v["state"] = "escalated"
            _n += 1
        # 24h 未恢复：保留 degraded，**不自动改代码/不重启**
        if (_v.get("state") == "degraded"
                and (_now - float(_v.get("first_seen") or _now)) > _HARD_ESCALATE_24H):
            _v["note"] = (_v.get("note") or "") + "｜24h 未恢复，保留 degraded（需人工）"
    if _n:
        _save_state(_st)
    return {"updated": _n, "total": len(_st), "ts": round(_now, 3)}


def report() -> dict:
    """★493.88 刀11：**批处理汇总**（每 5min / 每日报告用，不逐条通知）。"""
    _st = _load_state()
    _by_state: dict[str, int] = {}
    _by_class: dict[str, int] = {}
    for _v in _st.values():
        _by_state[str(_v.get("state"))] = _by_state.get(
            str(_v.get("state")), 0) + 1
        _by_class[str(_v.get("class"))] = _by_class.get(
            str(_v.get("class")), 0) + 1
    _top = sorted(_st.values(),
                  key=lambda x: -int(x.get("count") or 0))[:5]
    return {
        "schema": SCHEMA,
        "enabled": _on(),
        "total": len(_st),
        "by_state": dict(sorted(_by_state.items())),
        "by_class": dict(sorted(_by_class.items())),
        "top5": [{"sig": v.get("signature"), "source": v.get("source"),
                  "class": v.get("class"), "state": v.get("state"),
                  "count": v.get("count")} for v in _top],
        "note": ("只采集/聚合/分流：**不自动重启器官、不改代码**；"
                 "hard_fault 已在 note_soft 阶段分流，不进本队列"),
    }


def _load_state() -> dict:
    try:
        _p = _state_path()
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8", errors="replace") as _f:
                _d = json.load(_f)
            if isinstance(_d, dict):
                return _d
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="soft_injury::_load_state", level="debug")
    return {}


def _save_state(_st: dict) -> None:
    try:
        from nucleus.data.DataAccessLayer import safe_write_json
        _p = _state_path()
        safe_write_json(_p, _st, indent=1)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="soft_injury::_save_state", level="warning")


def _append(_row: dict) -> None:
    try:
        _p = _rows_path()
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(json.dumps({"schema": SCHEMA, "ts": round(time.time(), 3),
                                 **_row}, ensure_ascii=False) + "\n")
        _trim(_p)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="soft_injury::_append", level="debug")


def _trim(_p: str) -> None:
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            _lines = _f.readlines()
        _cut = time.time() - _TTL_SEC
        _keep = []
        for _l in _lines[-_RETAIN:]:
            _keep.append(_l)
        if len(_lines) > _RETAIN:
            with open(_p, "w", encoding="utf-8") as _f:
                _f.writelines(_keep)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="soft_injury::_trim", level="debug")
