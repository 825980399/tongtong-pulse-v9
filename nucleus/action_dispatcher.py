# -*- coding: utf-8 -*-
"""★493.437 A164 WP-2：ActionDispatcher 只读动作分派（纯适配器；默认开关关，观察不改终答）。

- 裁决链：goal_action + executor.capability_id → 既有只读 provider；不认 suggested_method 字符串。
- ActionResult 最小契约：schema_version=action_result_v1，11 字段。
- 只读 4 项：local_knowledge_retrieve / dialogue_state_query / self_awareness / code_learning_stats。
- external_search / tool_execute 一律 blocked（不执行、不联网）；无适配器 → unsupported。
- 只读 provider 缺/空/异常 → truthful_gap；evidence 为空不得 ok。
- 不重写 provider：只读适配器直接复用 PulseSelfReport / dialogue_state_view / InnerWorld 只读检索。
"""
from __future__ import annotations

import hashlib
import logging
import math
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.capability_plan import (
    CAPABILITY_IDS,
    PROVIDERS,
    resolve_provider_alias,
)
from nucleus.semantic_frame_v2 import GOAL_ACTIONS

_LOG = logging.getLogger("pulse.action_dispatcher")
SCHEMA_VERSION = "action_result_v1"
STATUSES = ("ok", "blocked", "needs_clarify", "unsupported", "error", "truthful_gap")
BLOCKED_CAPABILITIES = ("external_search", "tool_execute")
READONLY_CAPABILITIES = ("local_knowledge_retrieve", "dialogue_state_query",
                         "self_awareness", "code_learning_stats")
ACTION_RESULT_FIELDS = (
    "schema_version", "frame_id", "plan_id", "goal_id", "capability_id",
    "provider", "status", "evidence", "gap", "external_unverified", "elapsed_ms",
)
MAX_EVIDENCE = 5
MAX_EVIDENCE_ID_LEN = 80


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def _provider_alias(capability_id: str) -> str:
    _p = resolve_provider_alias(PROVIDERS.get(capability_id) or "")
    if _p:
        return _p
    if capability_id == "multi_step":
        return "multi_step:plan"
    return f"action_dispatch:{capability_id}" if capability_id else ""


def _m49440_search_action_on() -> bool:
    """★493.440 A164 WP-3：搜索动作适配总开关（默认 False；关=external_search 仍走 WP-2 blocked）。"""
    try:
        import config as _c49440
        return bool(getattr(_c49440, "ENABLE_M49432_SEARCH_ACTION", False))
    except Exception as _e49440:
        silent_exc(_e49440, where="nucleus.action_dispatcher.search_action_cfg",
                   level="debug")
        return False


def _m49462_confidence_decision_on() -> bool:
    """★493.462 A164 G2-WP3：置信度影子决策总开关（默认 False；关=逐字同基线）。"""
    try:
        import config as _c49462
        return bool(getattr(_c49462, "ENABLE_M49448_CONFIDENCE_DECISION", False))
    except Exception as _e49462:
        silent_exc(_e49462, where="nucleus.action_dispatcher.confidence_decision_cfg",
                   level="debug")
        return False


def _m49462_execution_fill_on() -> bool:
    """★493.462 A164 G2-WP3：WP1 execution 置信度填值开关（默认 False）。"""
    try:
        import config as _c49462f
        return bool(getattr(_c49462f, "ENABLE_M49448_EXECUTION_FILL", False))
    except Exception as _e49462f:
        silent_exc(_e49462f, where="nucleus.action_dispatcher.execution_fill_cfg",
                   level="debug")
        return False


def _normalize_evidence(capability_id: str, raw: Any) -> list[dict]:
    """把 provider 原始返回收敛为 evidence[]（仅 dict 项；统一 id/source/summary/unverified）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    _out: list[dict] = []
    for _i, _x in enumerate(raw):
        if not isinstance(_x, dict):
            continue
        _id = _x.get("id") or _x.get("node_id") or f"{capability_id}:{_i}"
        _src = _x.get("source") or capability_id
        _sum = _x.get("summary")
        if _sum is None:
            _sum = _x.get("value") or _x.get("content") or ""
        _unv = (_x.get("unverified") is True
                or _x.get("external_unverified") is True)
        _out.append({
            "id": _clip(_id, MAX_EVIDENCE_ID_LEN),
            "source": _clip(_src, 60),
            "summary": _clip(_sum, 120),
            "unverified": bool(_unv),
        })
        if len(_out) >= MAX_EVIDENCE:
            break
    return _out


def normalize_action_result(result: Any) -> dict:
    """把任意结果归一为合法 ActionResult（非法 status→error；ok 且无证据→truthful_gap）。"""
    _r = result if isinstance(result, dict) else {}
    _status = _r.get("status")
    if _status not in STATUSES:
        _status = "error"
    _gap = _clip(_r.get("gap"), 120)
    _ev = _normalize_evidence(str(_r.get("capability_id") or ""), _r.get("evidence"))
    if _status == "ok" and not _ev:
        _status = "truthful_gap"
        _gap = _gap or "empty_evidence"
    _el = _r.get("elapsed_ms")
    if (not isinstance(_el, (int, float)) or isinstance(_el, bool)
            or not math.isfinite(float(_el)) or float(_el) < 0):
        _el = 0.0
    return {
        "schema_version": SCHEMA_VERSION,
        "frame_id": _clip(_r.get("frame_id"), 64),
        "plan_id": _clip(_r.get("plan_id"), 64),
        "goal_id": _clip(_r.get("goal_id"), 16),
        "capability_id": _clip(_r.get("capability_id"), 64),
        "provider": _clip(_r.get("provider"), 120),
        "status": _status,
        "evidence": _ev,
        "gap": _gap,
        "external_unverified": bool(_r.get("external_unverified") is True),
        "elapsed_ms": round(float(_el), 3),
    }


def validate_action_result(result: Any) -> tuple[bool, str]:
    """ActionResult 契约校验（严格字段集 + status 6 枚举 + evidence 空不得 ok）。"""
    if not isinstance(result, dict):
        return False, "not_dict"
    if any(_k not in ACTION_RESULT_FIELDS for _k in result):
        return False, "additionalProperties"
    for _k in ACTION_RESULT_FIELDS:
        if _k not in result:
            return False, f"missing:{_k}"
    if result.get("schema_version") != SCHEMA_VERSION:
        return False, "schema_version"
    for _k in ("frame_id", "plan_id", "goal_id", "capability_id", "provider", "gap"):
        if not isinstance(result.get(_k), str):
            return False, _k
    if result.get("status") not in STATUSES:
        return False, "status"
    _ev = result.get("evidence")
    if not isinstance(_ev, list):
        return False, "evidence"
    for _item in _ev:
        if not isinstance(_item, dict):
            return False, "evidence_item"
        for _ek in ("id", "source", "summary", "unverified"):
            if _ek not in _item:
                return False, f"evidence:{_ek}"
    if result.get("status") == "ok" and not _ev:
        return False, "ok_without_evidence"
    if not isinstance(result.get("external_unverified"), bool):
        return False, "external_unverified"
    _el = result.get("elapsed_ms")
    if (not isinstance(_el, (int, float)) or isinstance(_el, bool)
            or not math.isfinite(float(_el)) or float(_el) < 0):
        return False, "elapsed_ms"
    return True, ""


def build_readonly_providers(context: Any = None) -> dict[str, Any]:
    """从只读资源构造 4 个 capability provider 适配器（不写盘/不联网；资源缺则不给适配器）。"""
    _ctx = context if isinstance(context, dict) else {}
    _prov: dict[str, Any] = {}
    _q = _clip(_ctx.get("question") or _ctx.get("raw_text") or "", 200)
    _kr = _ctx.get("knowledge_retrieve")
    _kn = _ctx.get("knowledge_nodes")
    if callable(_kr) or callable(_kn):
        def _p_knowledge():
            _raw = _kr(_q) if callable(_kr) else _kn(_q)
            if isinstance(_raw, str):
                _s = _raw.strip()
                if not _s:
                    return []
                _id = "knowledge:" + hashlib.sha1(
                    _s.encode("utf-8", errors="replace")).hexdigest()[:12]
                return [{"id": _id, "source": "local_knowledge_retrieve",
                         "summary": _s[:120], "unverified": False}]
            if isinstance(_raw, (list, tuple)):
                return [dict(_x) for _x in _raw if isinstance(_x, dict)]
            return []
        _prov["local_knowledge_retrieve"] = _p_knowledge
    _dv = _ctx.get("dialogue_state_view")
    _dvb = _ctx.get("dialogue_state_builder")
    _has_dv = (isinstance(_dv, dict) or callable(_dvb)
               or bool(_ctx.get("cid"))
               or _ctx.get("cortex") is not None
               or isinstance(_ctx.get("dialogue_state_snapshot"), dict))
    if _has_dv:
        def _p_dialogue():
            _view = _dv if isinstance(_dv, dict) else None
            if _view is None and callable(_dvb):
                _view = _dvb()
            if not isinstance(_view, dict):
                from nucleus.dialogue_state_view import (
                    build_dialogue_state_view as _bdv,
                )
                _view = _bdv(
                    cid=str(_ctx.get("cid") or ""),
                    cortex=_ctx.get("cortex"),
                    snapshot=_ctx.get("dialogue_state_snapshot"),
                    trace_row=_ctx.get("trace_row"),
                    inference_trace=_ctx.get("inference_trace"),
                )
            if not isinstance(_view, dict):
                return []
            _lt = _view.get("last_turn")
            if not isinstance(_lt, dict) or not _lt:
                return []
            _q1 = _clip(_lt.get("question") or "", 80)
            _a1 = _clip(_lt.get("answer_preview") or "", 80)
            _m1 = _clip(_lt.get("method") or "", 40)
            if not (_q1 or _a1 or _m1):
                return []
            return [{"id": "dialogue_state:last_turn",
                     "source": "dialogue_state_query",
                     "summary": f"{_m1}: {_a1 or _q1}"[:120],
                     "unverified": False}]
        _prov["dialogue_state_query"] = _p_dialogue
    _insp = _ctx.get("self_inspector")
    if _insp is not None:
        def _p_self_awareness():
            from organs.brain import PulseSelfReport as _psr
            return _psr.self_awareness_provider(_insp)
        _prov["self_awareness"] = _p_self_awareness
    _np = _ctx.get("node_pool")
    if _np is not None:
        def _p_code_learning():
            from organs.brain import PulseSelfReport as _psr
            return _psr.code_learning_provider(_np)
        _prov["code_learning_stats"] = _p_code_learning
    return _prov


def _finish(t0: float, **fields: Any) -> dict:
    _res = {
        "frame_id": fields.get("frame_id", ""),
        "plan_id": fields.get("plan_id", ""),
        "goal_id": fields.get("goal_id", ""),
        "capability_id": fields.get("capability_id", ""),
        "provider": fields.get("provider", ""),
        "status": fields.get("status", "unsupported"),
        "evidence": fields.get("evidence") or [],
        "gap": fields.get("gap", ""),
        "external_unverified": bool(fields.get("external_unverified") is True),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }
    return normalize_action_result(_res)


def dispatch(frame: Any, plan: Any, cid: Any = "", *,
             providers: dict | None = None, context: dict | None = None) -> dict:
    """薄适配器：按 goal_action + executor.capability_id 裁决并返回 ActionResult。

    - providers 显式注入（capability_id -> callable() -> list[dict]）；None 时从 context 构造只读适配器。
    - external_search/tool_execute 恒 blocked（不调用任何 provider、不联网）。
    - 只读 provider 缺/空/异常均收敛为 truthful_gap；异常不抛。
    """
    _t0 = time.perf_counter()
    _cid = "" if cid is None else str(cid)
    _f = frame if isinstance(frame, dict) else None
    _fid = _clip(_f.get("frame_id"), 64) if _f is not None else ""
    _pid = _clip(plan.get("plan_id"), 64) if isinstance(plan, dict) else ""
    _goals = _f.get("goals") if (_f is not None and isinstance(_f.get("goals"), list)) else []
    _gid = ""
    if _goals and isinstance(_goals[0], dict):
        _gid = _clip(_goals[0].get("goal_id"), 16)
    _base = {"frame_id": _fid, "plan_id": _pid, "goal_id": _gid}
    try:
        if _f is None:
            return _finish(_t0, **_base, status="unsupported", gap="frame_missing")
        _goal_action = _f.get("goal_action")
        if _goal_action not in GOAL_ACTIONS:
            return _finish(_t0, **_base, status="unsupported", gap="invalid_goal_action")
        _exec = _f.get("executor")
        if not isinstance(_exec, dict):
            return _finish(_t0, **_base, status="unsupported", gap="executor_missing")
        _cap = _clip(_exec.get("capability_id"), 64)
        _exec_prov = resolve_provider_alias(_exec.get("provider") or "")
        _fields = dict(_base, capability_id=_cap)
        if _f.get("needs_clarification") is True or _goal_action == "clarify":
            return _finish(_t0, **_fields, provider=_exec_prov, status="needs_clarify",
                           gap="clarify_required")
        if _goal_action == "none":
            return _finish(_t0, **_fields, provider=_exec_prov, status="unsupported",
                           gap="goal_action_none")
        if _cap not in CAPABILITY_IDS and _cap != "multi_step":
            return _finish(_t0, **_fields, provider=_exec_prov, status="unsupported",
                           gap="invalid_capability_id")
        # ★493.462 A164 G2-WP3：execution=0 影子门控（仅开关开；G1 澄清优先、none/非法能力之后）
        #   且须（WP1 填值开 或 帧显式 executor_unavailable），避免 EXECUTION_FILL=False 的默认真 0
        #   被误判为不可执行（开关组合误杀）。命中时不调用任何 provider。
        if _m49462_confidence_decision_on():
            _cd_confs = _f.get("confidences")
            _cd_exec = 0.0
            if isinstance(_cd_confs, dict):
                _cd_raw = _cd_confs.get("execution_confidence")
                if isinstance(_cd_raw, (int, float)) and not isinstance(_cd_raw, bool):
                    _cd_exec = float(_cd_raw) if math.isfinite(float(_cd_raw)) else 0.0
            _cd_uncs = _f.get("uncertainties")
            _cd_has_unc = (isinstance(_cd_uncs, (list, tuple))
                           and "executor_unavailable" in _cd_uncs)
            if ((_cd_exec <= 0.0) or _cd_has_unc) and (
                    _m49462_execution_fill_on() or _cd_has_unc):
                _LOG.debug("[493.462][G2-WP3] execution_gate cap=%s exec=%.2f unc=%s cid=%s",
                           _cap, _cd_exec, _cd_has_unc, _cid[:24])
                return _finish(_t0, **_fields, provider=_exec_prov,
                               status="unsupported", gap="executor_unavailable")
        if _goal_action in BLOCKED_CAPABILITIES or _cap in BLOCKED_CAPABILITIES:
            # ★493.440 A164 WP-3：开关开且 goal_action+capability 均为 external_search 时走搜索适配
            _m49440_search_path = bool(
                _m49440_search_action_on()
                and _goal_action == "external_search"
                and _cap == "external_search")
        else:
            _m49440_search_path = False
        if _m49440_search_path:
            if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) \
                    or not plan["steps"]:
                return _finish(_t0, **_fields, provider=_provider_alias(_cap),
                               status="unsupported", gap="plan_missing")
            _fields["plan_id"] = _clip(plan.get("plan_id"), 64)
            _step = None
            for _s in plan["steps"][:4]:
                if not isinstance(_s, dict):
                    continue
                if str(_s.get("capability_id") or "") != _cap:
                    continue
                if _step is None:
                    _step = _s
                if _gid and str(_s.get("goal_id") or "") == _gid:
                    _step = _s
                    break
            _fields["goal_id"] = _clip(
                (_step or {}).get("goal_id") or _gid or "g1", 16)
            _step_prov = resolve_provider_alias((_step or {}).get("provider") or "") \
                or _exec_prov or _provider_alias(_cap)
            _fields["provider"] = _step_prov
            from nucleus import search_action_adapter as _sa440
            _q440 = str((context.get("question") if isinstance(context, dict) else "")
                        or _f.get("raw_text") or "")
            if isinstance(providers, dict) and callable(providers.get(_cap)):
                try:
                    _raw440 = providers[_cap]()
                except Exception as _e_prov440:
                    silent_exc(_e_prov440,
                               where="nucleus.action_dispatcher.search_provider",
                               level="debug")
                    return _finish(_t0, **_fields, status="truthful_gap",
                                   gap=f"provider_error:{type(_e_prov440).__name__}")
                if isinstance(_raw440, dict) and "status" in _raw440 \
                        and isinstance(_raw440.get("evidence"), list):
                    _ev440 = _sa440.mark_external_unverified(_raw440.get("evidence"))
                    _st440 = _raw440.get("status")
                    _gp440 = _raw440.get("gap") if isinstance(_raw440.get("gap"), str) else ""
                    _prov440 = _sa440.PROVIDER_ALIAS
                else:
                    _ev440 = _sa440.extract_evidence("external_search", _raw440, _q440)
                    _st440 = "ok" if _ev440 else "truthful_gap"
                    _gp440 = "" if _ev440 else "empty_evidence"
                    _prov440 = _sa440.PROVIDER_ALIAS
                _fields["provider"] = _prov440 or _step_prov
                _LOG.debug("[493.440][WP-3] search action provider status=%s ev=%d cid=%s",
                           _st440, len(_ev440), _cid[:24])
                return _finish(_t0, **_fields, status=_st440, evidence=_ev440,
                               gap=_gp440, external_unverified=bool(_ev440))
            _ctx440 = dict(context) if isinstance(context, dict) else {}
            if _q440 and not _ctx440.get("question"):
                _ctx440["question"] = _q440
            _out440 = _sa440.SearchActionAdapter(_q440, context=_ctx440).run()
            _ev440 = _out440.get("evidence") if isinstance(_out440, dict) else []
            _ev440 = _ev440 if isinstance(_ev440, list) else []
            _st440 = (_out440.get("status") if isinstance(_out440, dict) else "")
            _st440 = _st440 if _st440 in STATUSES else "truthful_gap"
            _gp440 = (_out440.get("gap") if isinstance(_out440, dict)
                      and isinstance(_out440.get("gap"), str) else "")
            _fields["provider"] = _sa440.PROVIDER_ALIAS or _step_prov
            _LOG.debug("[493.440][WP-3] search action adapter status=%s ev=%d cid=%s",
                       _st440, len(_ev440), _cid[:24])
            return _finish(_t0, **_fields, status=_st440, evidence=_ev440,
                           gap=_gp440, external_unverified=bool(_ev440))
        if _goal_action in BLOCKED_CAPABILITIES or _cap in BLOCKED_CAPABILITIES:
            _bprov = _provider_alias(_cap) if _cap in BLOCKED_CAPABILITIES else _exec_prov
            _LOG.debug("[493.437][WP-2] blocked cap=%s goal_action=%s cid=%s",
                       _cap, _goal_action, _cid[:24])
            return _finish(_t0, **_fields, provider=_bprov or _exec_prov, status="blocked",
                           gap=f"blocked_readonly_only:{_cap or _goal_action}")
        if _cap not in READONLY_CAPABILITIES:
            return _finish(_t0, **_fields, provider=_exec_prov or _provider_alias(_cap),
                           status="unsupported", gap=f"adapter_missing:{_cap}")
        if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) \
                or not plan["steps"]:
            return _finish(_t0, **_fields, provider=_exec_prov, status="unsupported",
                           gap="plan_missing")
        _pid2 = _clip(plan.get("plan_id"), 64)
        _fields["plan_id"] = _pid2
        _step = None
        for _s in plan["steps"][:4]:
            if not isinstance(_s, dict):
                continue
            if str(_s.get("capability_id") or "") != _cap:
                continue
            if _step is None:
                _step = _s
            if _gid and str(_s.get("goal_id") or "") == _gid:
                _step = _s
                break
        if _step is None:
            _step = {"step_id": "s0", "goal_id": _gid or "g1",
                     "capability_id": _cap, "provider": _exec_prov,
                     "read_only": True}
        _fields["goal_id"] = _clip(_step.get("goal_id") or _gid or "", 16)
        _step_prov = resolve_provider_alias(_step.get("provider") or "") or _exec_prov \
            or _provider_alias(_cap)
        _fields["provider"] = _step_prov
        if _step.get("read_only") is False:
            return _finish(_t0, **_fields, status="blocked", gap="read_only_required")
        _prov_map = providers if isinstance(providers, dict) \
            else build_readonly_providers(context)
        _fn = _prov_map.get(_cap)
        if not callable(_fn):
            return _finish(_t0, **_fields, status="truthful_gap", gap="provider_missing")
        try:
            _raw = _fn()
        except Exception as _e_prov437:
            silent_exc(_e_prov437, where="nucleus.action_dispatcher.dispatch.provider",
                       level="debug")
            return _finish(_t0, **_fields, status="truthful_gap",
                           gap=f"provider_error:{type(_e_prov437).__name__}")
        _ev = _normalize_evidence(_cap, _raw)
        if not _ev:
            return _finish(_t0, **_fields, status="truthful_gap", gap="empty_evidence")
        _unv = any(bool(_x.get("unverified")) for _x in _ev)
        _LOG.debug("[493.437][WP-2] ok cap=%s prov=%s ev=%d cid=%s",
                   _cap, _step_prov, len(_ev), _cid[:24])
        return _finish(_t0, **_fields, status="ok", evidence=_ev,
                       external_unverified=_unv)
    except Exception as _e_disp437:
        silent_exc(_e_disp437, where="nucleus.action_dispatcher.dispatch", level="debug")
        return _finish(_t0, **_base, status="error",
                       gap=f"dispatch_error:{type(_e_disp437).__name__}")


def intent_method_mismatch(suggested_method: Any, actual_method: Any) -> bool:
    """实际 method 与建议 method 均非空且不一致 → True（不静默，交由 trace 记异常）。"""
    _s = _clip(suggested_method, 64).strip()
    _a = _clip(actual_method, 64).strip()
    return bool(_s and _a and _s != _a)


def reconcile_trace_fields(frame: Any, result: Any, *,
                           suggested_method: Any = "",
                           actual_method: Any = "") -> dict:
    """只读对账：把 ActionResult 映射为 trace 回写字段（无值不写键；不写 handled_by）。"""
    _f = frame if isinstance(frame, dict) else {}
    _r = result if isinstance(result, dict) else {}
    _out: dict[str, Any] = {}
    _fid = _clip(_r.get("frame_id") or _f.get("frame_id"), 64)
    _pid = _clip(_r.get("plan_id"), 64)
    _status = _clip(_r.get("status"), 24)
    _prov = _clip(_r.get("provider"), 120)
    if _fid:
        _out["frame_id"] = _fid
    if _pid:
        _out["plan_id"] = _pid
    if _status:
        _out["action_status"] = _status
    if _prov:
        _out["provider"] = _prov
    _eids: list[str] = []
    _ev = _r.get("evidence")
    if isinstance(_ev, list):
        for _i, _x in enumerate(_ev):
            if not isinstance(_x, dict):
                continue
            _id = _clip(_x.get("id") or _x.get("node_id") or f"{_status}:{_i}",
                        MAX_EVIDENCE_ID_LEN).strip()
            if _id and _id not in _eids:
                _eids.append(_id)
            if len(_eids) >= 10:
                break
    _out["evidence_ids"] = _eids
    if intent_method_mismatch(suggested_method, actual_method):
        _out["action_anomaly"] = "intent_method_mismatch"
    return _out
