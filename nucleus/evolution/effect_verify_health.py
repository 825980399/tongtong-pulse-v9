# -*- coding: utf-8 -*-
"""效果验证（effect_verify）健康读数（★411 批刀2）。

T0 实测：任务书的诊断**被推翻**
------------------------------
任务书说「`PatchManager` 里 effect_verify 调用被 try/except 吞了，导致 10-25 后停更」。

实测三件事都不成立：

1. `config.ENABLE_EVOLUTION_EFFECT_VERIFY = True`（开关是开的）；
2. 调用点在 `PatchManager.py:5170`，`except` 分支是
   `_module_logger.warning(...)` —— **不是静默**；
3. 真正断的是**上游供给**：`patch_history.json` 87 条里最近一次 `applied=True`
   是 **10-14 16:40**，之后全失败；`data/audit/failed_patches/` 里 10-31 的三条
   失败原因全是 **stage 2a 入库前静态闸**（`try 块不平衡`）——
   **补丁根本没走到 apply**，自然不会有新的 effect_verify。

所以本模块不"恢复触发"（它没坏），而是把**"效果验证到底停在哪一环"**变成可读读数：

  * :func:`derive_state` —— 单条补丁的派生状态
    `passed / failed / unverifiable / missing`（**由 verdicts 反查，不改既有字段**）；
  * :func:`stale_info` —— `effect_verify.json` 的 `updated` 多久没动（>24h 即 stale）；
  * :func:`snapshot_block` —— 给 `health_snapshot` 的 `world_model.effect_verify_stale`；
  * :func:`summarize_history` —— 全量分布（passed/failed/unverifiable/missing 各几条）。

语义纪律
--------
* `missing` 与 `unverifiable` 是**两件事**：前者"从没验证过"，后者"验证过但判不了"
  （`passed is None`）。合并会让人以为"全都没验过"。
* `stale` 只在**能读到 `updated`** 时判定；读不到 ⇒ `None`（不填 False 冒充"不旧"）。
"""

from __future__ import annotations

import io
import json
import os
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("EffectVerifyHealth")

_M411_EV_VERSION = "411.3"

#: 判定新鲜期（任务书：超过 24h 未变即 stale）
STALE_AFTER_SEC = 86400.0

# ★493.105 刀3（G-35）：stale 分级阈值（warn / error 两档，常量可 config 覆盖）。
#   age>24h ⇒ WARNING，age>72h ⇒ ERROR（字段 effect_verify_stale_level）。
STALE_WARN_AFTER_SEC = 86400.0      # >24h ⇒ "warn"
STALE_ERROR_AFTER_SEC = 259200.0    # >72h ⇒ "error"

#: 派生状态四值（不同事实不同措辞）
STATE_PASSED = "passed"
STATE_FAILED = "failed"
STATE_UNVERIFIABLE = "unverifiable"
STATE_MISSING = "missing"
ALL_STATES: tuple[str, ...] = (STATE_PASSED, STATE_FAILED,
                               STATE_UNVERIFIABLE, STATE_MISSING)

_DATA_DIR: str | None = None


def enabled() -> bool:
    """灰度开关 `ENABLE_M411_EFFECT_VERIFY_HEALTH`；缺省 True（纯读数，无副作用）。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M411_EFFECT_VERIFY_HEALTH", True))
    except Exception as _e:
        silent_exc(_e, where="evolution.effect_verify_health:enabled", level="debug")
        return True


def project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def data_root() -> str:
    return _DATA_DIR or os.path.join(project_root(), "data")


def set_data_dir(path: str | None) -> None:
    global _DATA_DIR
    _DATA_DIR = path


def verify_path() -> str:
    return os.path.join(data_root(), "evolution", "effect_verify.json")


def history_path() -> str:
    return os.path.join(data_root(), "patches", "patch_history.json")


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as _f:
            return json.load(_f)
    except Exception as _e:
        silent_exc(_e, where="evolution.effect_verify_health:_read_json", level="debug")
        return None


def load_verdicts(path: str | None = None) -> dict[str, dict]:
    """读 `effect_verify.json` 的 `verdicts`（真实形态是 **dict**，键为 patch_id）。"""
    _d = _read_json(path or verify_path())
    if not isinstance(_d, dict):
        return {}
    _v = _d.get("verdicts")
    if isinstance(_v, dict):
        return {str(k): (x if isinstance(x, dict) else {}) for k, x in _v.items()}
    if isinstance(_v, list):
        # 兼容 list 形态（老版本/其他写入方）
        _out = {}
        for _x in _v:
            if isinstance(_x, dict):
                _pid = str(_x.get("patch_id") or _x.get("id") or "")
                if _pid:
                    _out[_pid] = _x
        return _out
    return {}


def derive_state(patch: Any, verdicts: dict[str, dict]) -> tuple[str, str]:
    """单条补丁的派生状态。

    Returns:
        ``(state, reason)``。顺序：先看补丁自带 verdict 字段，再反查 verdicts 表 ——
        因为这个字段是**派生**的，不能覆盖既有事实。
    """
    if not isinstance(patch, dict):
        return STATE_MISSING, "not_a_dict"
    _pid = str(patch.get("id") or "")
    # ① 老字段（`effect_verified` 是 no_regression 语义，缺省才算）
    _v = verdicts.get(_pid) if _pid else None
    if isinstance(_v, dict):
        _p = _v.get("passed")
        if _p is True:
            return STATE_PASSED, str(_v.get("reason") or "")[:80]
        if _p is False:
            return STATE_FAILED, str(_v.get("reason") or "")[:80]
        return STATE_UNVERIFIABLE, "verdict_passed_is_none"
    # ② 补丁上是否已有判定痕迹（不回读 verdicts 表也能判）
    if patch.get("effect_verified") is True:
        return STATE_PASSED, "patch.effect_verified=True（非 verdicts 表来源）"
    if patch.get("effect_verified") is False:
        return STATE_FAILED, "patch.effect_verified=False（非 verdicts 表来源）"
    if not patch.get("applied"):
        return STATE_MISSING, "patch_not_applied"
    return STATE_MISSING, "no_verdict_record"


def summarize_history(history: Any = None, verdicts: dict[str, dict] | None = None,
                      limit: int = 0) -> dict[str, Any]:
    """全量分布 + 最近应用时刻（"停更停在哪一环"的核心取证）。"""
    _h = history if isinstance(history, list) else _read_json(history_path())
    _rows = _h if isinstance(_h, list) else []
    if limit:
        _rows = _rows[:int(limit)]
    _v = verdicts if isinstance(verdicts, dict) else load_verdicts()
    _counts = {s: 0 for s in ALL_STATES}
    _applied = 0
    _last_applied_ts = 0.0
    for _p in _rows:
        _s, _ = derive_state(_p, _v)
        _counts[_s] = _counts.get(_s, 0) + 1
        if isinstance(_p, dict) and _p.get("applied") is True:
            _applied += 1
            try:
                _t = float(_p.get("applied_at") or _p.get("saved_at") or 0.0)
            except (TypeError, ValueError) as _e:
                silent_exc(_e, where="evolution.effect_verify_health:summarize_history:ts",
                           level="debug")
                _t = 0.0
            _last_applied_ts = max(_last_applied_ts, _t)
    return {
        "total": len(_rows),
        "applied": _applied,
        "states": _counts,
        "verdicts_total": len(_v),
        "last_applied_ts": round(_last_applied_ts, 3) if _last_applied_ts > 0 else None,
        "last_applied_at": (time.strftime("%Y-%m-%d %H:%M:%S",
                                         time.localtime(_last_applied_ts))
                            if _last_applied_ts > 0 else ""),
        "note": ("`missing` = 从没验证过；`unverifiable` = 验过但判不了（passed is None）"
                 "—— 两者不可合并"),
    }


def _verdict_ts(v: Any) -> float:
    """单条 verdict 的"验证时刻"（兼容 verified_at / checked_at）。"""
    if not isinstance(v, dict):
        return 0.0
    try:
        return float(v.get("verified_at") or v.get("checked_at") or 0.0)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="evolution.effect_verify_health:_verdict_ts", level="debug")
        return 0.0


def _last_verify_ts(verdicts: dict[str, dict]) -> tuple[float, float]:
    """★493.146 刀1：分离「正常 verify」与「reconcile 批量补记」两个时钟。

    `effect_verify.json` 的 `updated` 是**混合写时钟**（verify/mark_fixed/
    check_recurrence/reconcile_verdicts 都写它）⇒ 只看 `updated` 会把
    「11-26 的 76 条 reconcile 批量补记」误当成「刚验证过」。

    Returns:
        ``(last_normal_verify_ts, last_reconcile_ts)``；无记录返回 0.0。
    """
    _normal = 0.0
    _rec = 0.0
    for _v in (verdicts or {}).values():
        _t = _verdict_ts(_v)
        if _t <= 0:
            continue
        if isinstance(_v, dict) and _v.get("reconciled") is True:
            _rec = max(_rec, _t)
        else:
            _normal = max(_normal, _t)
    return _normal, _rec


def stale_info(path: str | None = None, now: float | None = None,
               stale_after_sec: float = STALE_AFTER_SEC,
               history_file: str | None = None) -> dict[str, Any]:
    """`effect_verify.json` 的新鲜度 —— **★493.146 刀1：三时钟口径**。

    旧口径只看 `effect_verify.json` 的 `updated`（混合写时钟：verify / mark_fixed /
    check_recurrence / reconcile_verdicts 都写它）⇒ 把「没有新 apply」误报成「台账 stale」。
    新口径按**业务因果**判：

    - `last_apply_ts`：最近一次补丁真正 apply 的时刻（`patch_history.json`）
    - `last_normal_verify_ts`：最近一次**正常** verify（`reconciled != True`）
    - `last_reconcile_ts`：最近一次 reconcile 批量补记（`reconciled == True`）

    状态机（优先级从上到下）：
        文件不可读 → missing/broken/unknown（保持旧行为）
        **没有 apply 过** → ``idle`` / stale=False / reason=no_apply_ever
        **很久没 apply**（> stale_after_sec）→ ``idle`` / stale=False / reason=no_recent_apply
        **apply 后没 verify**（last_normal < last_apply）→ ``stale`` / stale=True
        其余 → ``ok``

    Returns:
        ``{"state": ok|idle|stale|missing|broken|unknown, "updated": float|None,
           "age_sec": float|None, "stale": bool|None, "path": str, "reason": str,
           "idle": bool, "last_apply_ts": float|None,
           "last_normal_verify_ts": float|None, "last_reconcile_ts": float|None}``

        ★`stale=None` 表示**判不了**（读不到 `updated`），不是"不旧"。
    """
    _p = path or verify_path()
    _out: dict[str, Any] = {"state": "missing", "updated": None, "age_sec": None,
                            "stale": None, "path": _p, "reason": "",
                            "idle": False, "last_apply_ts": None,
                            "last_normal_verify_ts": None, "last_reconcile_ts": None}
    if not os.path.exists(_p):
        _out["reason"] = "file_not_found"
        return _out
    _d = _read_json(_p)
    if not isinstance(_d, dict):
        _out["state"] = "broken"
        _out["reason"] = "not_a_dict_or_unreadable"
        return _out
    try:
        _upd = float(_d.get("updated") or 0.0)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="evolution.effect_verify_health:stale_info:updated", level="debug")
        _upd = 0.0
    if _upd <= 0:
        _out["state"] = "unknown"
        _out["reason"] = "updated_missing"
        return _out

    # —— 三时钟 ——
    try:
        _hist = summarize_history(history=_read_json(history_file) if history_file else None)
    except Exception as _e_hist:
        silent_exc(_e_hist, where="evolution.effect_verify_health:stale_info:history",
                   level="debug")
        _hist = {}
    _last_apply = _hist.get("last_applied_ts")
    _normal_ts, _rec_ts = _last_verify_ts(load_verdicts(_p))
    _out.update({
        "last_apply_ts": _last_apply,
        "last_normal_verify_ts": round(_normal_ts, 3) if _normal_ts > 0 else None,
        "last_reconcile_ts": round(_rec_ts, 3) if _rec_ts > 0 else None,
    })

    _now = float(now if now is not None else time.time())
    _age = round(max(0.0, _now - _upd), 1)
    _out.update({"updated": round(_upd, 3), "age_sec": _age})

    if not _last_apply:
        _out.update({"state": "idle", "stale": False, "idle": True,
                     "reason": "no_apply_ever"})
        return _out
    if _now - float(_last_apply) > float(stale_after_sec):
        _out.update({"state": "idle", "stale": False, "idle": True,
                     "reason": "no_recent_apply"})
        return _out
    if _normal_ts < float(_last_apply):
        _out.update({"state": "stale", "stale": True, "idle": False,
                     "reason": "apply_without_verify"})
        return _out
    _out.update({"state": "ok", "stale": False, "idle": False})
    return _out


def _stale_thresholds() -> tuple[float, float]:
    """★493.105 刀3：warn/error 阈值（可 config 覆盖，读不到用默认，保持可回滚）。"""
    _w, _e = STALE_WARN_AFTER_SEC, STALE_ERROR_AFTER_SEC
    try:
        import config as _c
        _w = float(getattr(_c, "M493105_EFFECT_VERIFY_STALE_WARN_SEC", _w) or _w)
        _e = float(getattr(_c, "M493105_EFFECT_VERIFY_STALE_ERROR_SEC", _e) or _e)
    except Exception as _ex:  # noqa: BLE001
        silent_exc(_ex, where="evolution.effect_verify_health:_stale_thresholds",
                   level="debug")
    return _w, _e


def stale_level(path: str | None = None, now: float | None = None) -> str | None:
    """★493.105 刀3：`effect_verify.json` 新鲜度分级。

    Returns:
        ``"ok"``（age≤24h）/ ``"warn"``（24h<age≤72h）/ ``"error"``（age>72h）；
        读不到 `updated`（stale 判不了）⇒ ``None``（不冒充 ok）。
    """
    _w, _e = _stale_thresholds()
    _s = stale_info(path=path, now=now, stale_after_sec=_w)
    # ★493.146 刀1：idle（没活干）不是 stale，不报警
    if _s.get("idle"):
        return "ok"
    if _s["stale"] is None or _s["age_sec"] is None:
        return None
    if _s["age_sec"] > _e:
        return "error"
    if _s["age_sec"] > _w:
        return "warn"
    return "ok"


#: ★493.105 刀3：告警限频状态（上次级别 + 时间戳），避免每次健康快照刷屏。
_ALERT_STATE: dict[str, Any] = {"level": None, "ts": 0.0}


def _safe_log(level: str, msg: str) -> None:
    """容错日志（logger 可能为 None 或抛异常，遵循 silent_exc 门禁）。"""
    if _module_logger is None:
        return
    try:
        getattr(_module_logger, level)(msg)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.effect_verify_health:_safe_log", level="debug")


def _emit_alert(_s: dict[str, Any], _lv: str | None) -> None:
    """★493.105 刀3：stale 分级告警（warn/error 记日志；限频，同级别不重复刷）。"""
    if _lv not in ("warn", "error"):
        return
    _renotify = 3600.0
    try:
        import config as _c
        _renotify = float(getattr(_c, "M493105_EFFECT_VERIFY_STALE_RENOTIFY_SEC",
                                  _renotify) or _renotify)
    except Exception as _ex:  # noqa: BLE001
        silent_exc(_ex, where="evolution.effect_verify_health:_emit_alert:cfg",
                   level="debug")
    _now = time.time()
    if (_lv == _ALERT_STATE["level"]
            and _now - float(_ALERT_STATE["ts"]) < _renotify):
        return
    _ALERT_STATE["level"] = _lv
    _ALERT_STATE["ts"] = _now
    _msg = ("[effect_verify] 效果验证台账 stale=%s: age_sec=%s, state=%s"
            % (_lv, _s.get("age_sec"), _s.get("state")))
    _safe_log("error" if _lv == "error" else "warning", _msg)


def snapshot_block(now: float | None = None) -> dict[str, Any]:
    """给 `health_snapshot.world_model` 的两三个字段（任务书要求 `effect_verify_stale`）。"""
    _s = stale_info(now=now)
    _lv = stale_level(now=now)
    _emit_alert(_s, _lv)
    return {
        "effect_verify_stale": _s["stale"],
        "effect_verify_state": _s["state"],
        "effect_verify_age_sec": _s["age_sec"],
        "effect_verify_updated": _s["updated"],
        "effect_verify_stale_level": _lv,
        # ★493.146 刀1：idle 态与三时钟（观测口径）
        "effect_verify_idle": bool(_s.get("idle")),
        "last_apply_ts": _s.get("last_apply_ts"),
        "last_normal_verify_ts": _s.get("last_normal_verify_ts"),
        "last_reconcile_ts": _s.get("last_reconcile_ts"),
    }


def annotate(history: Any = None, verdicts: dict[str, dict] | None = None,
             dry_run: bool = True, path: str | None = None) -> dict[str, Any]:
    """给 `patch_history.json` 补**派生字段** `effect_verify_state`（不动既有字段）。

    Returns:
        ``{"ok", "path", "scanned", "changed", "states", "written", "reason"}``
    """
    _p = path or history_path()
    _h = history if isinstance(history, list) else _read_json(_p)
    if not isinstance(_h, list):
        return {"ok": False, "path": _p, "scanned": 0, "changed": 0, "states": {},
                "written": False, "reason": "history_not_a_list"}
    _v = verdicts if isinstance(verdicts, dict) else load_verdicts()
    _changed = 0
    _counts: dict[str, int] = {s: 0 for s in ALL_STATES}
    for _row in _h:
        if not isinstance(_row, dict):
            continue
        _s, _why = derive_state(_row, _v)
        _counts[_s] = _counts.get(_s, 0) + 1
        if _row.get("effect_verify_state") != _s:
            _row["effect_verify_state"] = _s
            _row["effect_verify_state_reason"] = _why
            _changed += 1
    if dry_run or _changed == 0:
        return {"ok": True, "path": _p, "scanned": len(_h), "changed": _changed,
                "states": _counts, "written": False,
                "reason": "dry_run" if dry_run else "no_change"}
    _tmp = _p + ".tmp411"
    try:
        with io.open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_h, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _p)
        return {"ok": True, "path": _p, "scanned": len(_h), "changed": _changed,
                "states": _counts, "written": True, "reason": ""}
    except Exception as _e:
        silent_exc(_e, where="evolution.effect_verify_health:annotate:write", level="warning")
        return {"ok": False, "path": _p, "scanned": len(_h), "changed": _changed,
                "states": _counts, "written": False,
                "reason": "write_failed:%s" % type(_e).__name__}


def reconcile_verdicts(history: Any = None, dry_run: bool = False) -> dict[str, Any]:
    """★493.105 刀3（G-35）：把 `applied=True` 但 `verdicts` 表**缺记录**的补丁，
    用其自带真实信号按 446 严格口径**补记** verdict（对账回灌，不是伪造）。

    信号映射（与 `EvolutionEffectVerifier.verify()` 逐字同源）：
      · `problem_gone` ← `problem_gone_from_reprobe(patch)`（`reprobe_verdict` 映射表）
      · `function_ok` ← `patch.runtime_verify_result.verified`
      · `perf_ok`    ← None（历史补丁无性能数据 ⇒ 三维恒缺一维）

    因此绝大多数补记的 `passed=None`（覆盖不足，不奖不罚），仅 `partial_fix`
    这类 `problem_gone=False` 的补记 `passed=False`——**不伪造任何"通过"**。
    每条补记带 `reconciled=True` + `reconcile_source`，可审计、可回滚。

    Returns:
        ``{"ok", "dry_run", "scanned", "reconciled", "passed_true", "passed_false",
           "passed_none", "written", "reason"}``
    """
    _h = history if isinstance(history, list) else _read_json(history_path())
    if not isinstance(_h, list):
        return {"ok": False, "dry_run": dry_run, "scanned": 0, "reconciled": 0,
                "passed_true": 0, "passed_false": 0, "passed_none": 0,
                "written": False, "reason": "history_not_a_list"}
    try:
        from nucleus.evolution.EvolutionEffectVerifier import (
            EvolutionEffectVerifier, get_effect_verifier)
    except Exception as _imp:  # noqa: BLE001
        silent_exc(_imp, where="evolution.effect_verify_health:reconcile_verdicts:import",
                   level="warning")
        return {"ok": False, "dry_run": dry_run, "scanned": 0, "reconciled": 0,
                "passed_true": 0, "passed_false": 0, "passed_none": 0,
                "written": False, "reason": "import_failed:%s" % type(_imp).__name__}

    _ver = get_effect_verifier()
    _verdicts = _ver._verdicts
    _stats: dict[str, Any] = {"scanned": 0, "reconciled": 0, "passed_true": 0,
                              "passed_false": 0, "passed_none": 0}
    for _p in _h:
        if not isinstance(_p, dict) or _p.get("applied") is not True:
            continue
        _pid = str(_p.get("id") or "")
        if not _pid or _pid in _verdicts:
            continue
        _stats["scanned"] += 1
        _pg, _pg_note = EvolutionEffectVerifier.problem_gone_from_reprobe(_p)
        _rvr = _p.get("runtime_verify_result") or {}
        _fok = _rvr.get("verified") if isinstance(_rvr, dict) else None
        if not isinstance(_fok, bool):
            _fok = None
        # 判据与 verify() 逐字同构（perf 恒 None ⇒ 三维永缺一维，len==3 恒不触发）
        _d1, _d2, _d3 = _pg, _fok, None
        _known = [d for d in (_d1, _d2, _d3) if d is not None]
        if not _known:
            _passed, _delta = None, 0
        elif _d1 is False:
            _passed, _delta = False, -15
        elif _d1 is None:
            _passed, _delta = None, 0
        elif False in _known:
            _passed, _delta = False, -10
        elif len(_known) == 3:
            _passed, _delta = True, 10
        else:
            _passed, _delta = None, 0
        if _passed is True and _d1 is not True:
            _passed, _delta = None, 0
        _verdict = {
            "patch_id": _pid,
            "file": _p.get("file", ""),
            "issue_type": _p.get("issue_type", ""),
            "passed": _passed,
            "trust_delta": _delta,
            "reason": "[493.105 刀3 对账补记] problem_gone=%r function_ok=%r %s" % (
                _d1, _d2, _pg_note),
            "dims": {
                "problem_gone": _d1, "function_ok": _d2, "perf_ok": _d3,
                "notes": [_pg_note, "runtime_verify_result.verified", "perf 未测量"],
            },
            "perf_delta_ms": None, "perf_p95_ms": None, "perf_mem_mb": None,
            "perf_ab_mode": "",
            "strict": True,
            "baseline_errors": _p.get("baseline_errors"),
            "baseline_source": _p.get("baseline_source"),
            "verified_at": time.time(),
            "reconciled": True,
            "reconcile_source": "493.105 刀3",
        }
        _stats["reconciled"] += 1
        if _passed is True:
            _stats["passed_true"] += 1
        elif _passed is False:
            _stats["passed_false"] += 1
        else:
            _stats["passed_none"] += 1
        _verdicts[_pid] = _verdict

    if dry_run or _stats["reconciled"] == 0:
        return {"ok": True, "dry_run": dry_run, "written": False,
                "reason": "dry_run" if dry_run else "nothing_to_reconcile", **_stats}
    try:
        _ver.save()
        return {"ok": True, "dry_run": False, "written": True, "reason": "", **_stats}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.effect_verify_health:reconcile_verdicts:save",
                   level="warning")
        return {"ok": False, "dry_run": False, "written": False,
                "reason": "save_failed:%s" % type(_e).__name__, **_stats}


def reconcile_once() -> dict[str, Any]:
    """★493.105 刀3：受开关 `M493105_EFFECT_VERIFY_RECONCILE` 控制的入口。

    开关关 ⇒ 零行为变化（不读、不写、不补记）。供每日调度钩子调用。
    """
    try:
        import config as _c
        if not bool(getattr(_c, "M493105_EFFECT_VERIFY_RECONCILE", True)):
            return {"ok": True, "skipped": True, "reason": "switch_off"}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.effect_verify_health:reconcile_once:cfg",
                   level="debug")
    return reconcile_verdicts(dry_run=False)


#: ★493.105 刀3：每日钩子唯一名（重复注册靠它去重）。
EV_RECONCILE_HOOK = "m493105_effect_verify_reconcile"


def register_effect_verify_reconcile_schedule(scheduler: Any = None) -> Any:
    """★493.105 刀3：把 effect_verify 对账补记挂进 DailyScheduler 每日钩子。

    开关 `M493105_EFFECT_VERIFY_RECONCILE` 关 ⇒ 零行为（返回 None，不挂钩子）。
    返回挂载后的调度器实例；调度器不可用时返回 None（不影响启动）。
    """
    try:
        import config as _c
        if not bool(getattr(_c, "M493105_EFFECT_VERIFY_RECONCILE", True)):
            return None
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.effect_verify_health:register:cfg",
                   level="debug")
    try:
        from nucleus.self_awareness.DailyScheduler import get_daily_scheduler
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.effect_verify_health:register:import",
                   level="debug")
        return None
    _sched = scheduler or get_daily_scheduler()
    if _sched is None:
        return None
    try:
        if hasattr(_sched, "add_daily_hook"):
            _sched.add_daily_hook(EV_RECONCILE_HOOK, reconcile_once)
        else:
            setattr(_sched, "_m493105_ev_reconcile_attached", True)  # 兜底：仅记归属
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution.effect_verify_health:register:hook",
                   level="warning")
        return None
    return _sched


def version() -> str:
    return _M411_EV_VERSION
