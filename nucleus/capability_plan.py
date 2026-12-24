# -*- coding: utf-8 -*-
"""493.403 WP-A：CapabilityPlan 影子计划（纯函数，不调用 provider/工具/网络/读盘）。"""
from __future__ import annotations

import json
import logging
import math
import time
from typing import Any

_LOG = logging.getLogger(__name__)
SCHEMA_VERSION = "capability_plan_v1"
CAPABILITY_IDS = ("local_knowledge_retrieve", "external_search", "dialogue_state_query",
                  "code_learning_stats", "self_awareness", "legs_learn_log",
                  "experience_retrieve", "tool_execute")
ON_FAILURE = ("abort", "skip_step", "fallback_truthful_gap")
# ★493.434 A164 WP-0：provider 稳定 module:function 别名（不再写行号字符串）
_PROVIDERS = {
    "local_knowledge_retrieve": "pulse_knowledge_retriever:retrieve",
    "external_search": "pulse_controller:search",
    "dialogue_state_query": "dialogue_state_view:build",
    "code_learning_stats": "pulse_self_report:code_learning_provider",
    "self_awareness": "pulse_self_report:self_awareness_provider",
    "legs_learn_log": "pulse_self_report:legs_learn_provider",
    "experience_retrieve": "pulse_inner_world:lookup_experience",
    "tool_execute": "tool_registry:execute",
}
PROVIDERS = _PROVIDERS
#: 旧行号/签名 provider 字符串 → 稳定别名（旧读兼容；一一对应；旧字符串仍可解析）
PROVIDER_ALIAS_LEGACY = {
    "PulseKnowledgeRetriever.py:117": "pulse_knowledge_retriever:retrieve",
    "PulseController.py:4247+SearchIntentClassifier.py:57": "pulse_controller:search",
    "DialogueStateView (PulseCortex._m345_dialog_ctx)": "dialogue_state_view:build",
    "PulseCortex._maybe_append_self_state:570": "pulse_self_report:code_learning_provider",
    "PulseInnerWorld._generate_self_awareness_snapshot:15539": "pulse_self_report:self_awareness_provider",
    "PulseLegs._write_learn_log:1708 (WP-C 查；WP-A 仅计划项)": "pulse_self_report:legs_learn_provider",
    "PulseInnerWorld._m269_lookup_experience": "pulse_inner_world:lookup_experience",
    "ToolRegistry.execute": "tool_registry:execute",
}
PROVIDER_ALIAS_LEGACY_REVERSE = {v: k for k, v in PROVIDER_ALIAS_LEGACY.items()}


def resolve_provider_alias(provider: Any) -> str:
    """★493.434：稳定别名解析（旧行号字符串→稳定别名；新别名/未知原样返回）。"""
    _p = "" if provider is None else str(provider)
    if _p in PROVIDER_ALIAS_LEGACY:
        return PROVIDER_ALIAS_LEGACY[_p]
    if _p in _PROVIDERS.values():
        return _p
    return _p
_CAP_STEPS = {
    "learn_about": ("local_knowledge_retrieve", "legs_learn_log"),
    "analyze_defect": ("self_awareness", "code_learning_stats"),
    "self_status": ("self_awareness", "dialogue_state_query"),
    "external_search": ("external_search",),
    "execute_tool": ("tool_execute",),
    "understand_code": ("code_learning_stats", "local_knowledge_retrieve"),
    "review_self": ("self_awareness",),
    "chat": ("dialogue_state_query",),
}


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def validate_capability_plan(plan: Any) -> tuple[bool, str]:
    if not isinstance(plan, dict):
        return False, "not_dict"
    if any(k not in ("schema_version", "plan_id", "frame_id", "status", "steps") for k in plan):
        return False, "additionalProperties"
    for k in ("schema_version", "plan_id", "frame_id", "status", "steps"):
        if k not in plan:
            return False, f"missing:{k}"
    if plan.get("schema_version") != SCHEMA_VERSION:
        return False, "schema_version"
    if plan.get("status") != "shadow_ready":
        return False, "status"
    if not isinstance(plan.get("frame_id"), str) or not plan["frame_id"].startswith("sf_"):
        return False, "frame_id"
    if plan.get("plan_id") != "cp_" + plan.get("frame_id", ""):
        return False, "plan_id"
    _steps = plan.get("steps")
    if not isinstance(_steps, list) or not (1 <= len(_steps) <= 4):
        return False, "steps_len"
    for _s in _steps:
        if not isinstance(_s, dict):
            return False, "step_type"
        if not isinstance(_s.get("step_id"), str) or not _s["step_id"].startswith("s"):
            return False, "step_id"
        if not isinstance(_s.get("goal_id"), str) or not _s["goal_id"].startswith("g"):
            return False, "goal_id"
        if _s.get("capability_id") not in CAPABILITY_IDS:
            return False, "capability_id"
        if "timeout_ms" in _s and (not isinstance(_s["timeout_ms"], (int, float))
                                   or isinstance(_s["timeout_ms"], bool)
                                   or not math.isfinite(float(_s["timeout_ms"]))
                                   or float(_s["timeout_ms"]) > 5000):
            return False, "timeout_ms"
        if "max_attempts" in _s and (not isinstance(_s["max_attempts"], int)
                                     or isinstance(_s["max_attempts"], bool)
                                     or not (1 <= _s["max_attempts"] <= 2)):
            return False, "max_attempts"
        if "on_failure" in _s and _s["on_failure"] not in ON_FAILURE:
            return False, "on_failure"
        if "read_only" in _s and not isinstance(_s["read_only"], bool):
            return False, "read_only"
    return True, ""


def build_shadow_plan(frame: dict | None) -> dict | None:
    """按 SemanticFrame goals/evidence_needs 生成影子 CapabilityPlan；不执行任何能力。"""
    if not isinstance(frame, dict):
        return None
    _fid = frame.get("frame_id")
    _goals = frame.get("goals")
    if not isinstance(_fid, str) or not _fid.startswith("sf_") or not isinstance(_goals, list) or not _goals:
        return None
    _steps = []
    _step_n = 0
    for _g in _goals[:4]:
        if not isinstance(_g, dict):
            continue
        _gid = _g.get("goal_id")
        if not isinstance(_gid, str) or not _gid.startswith("g"):
            continue
        _gt = str(_g.get("goal_type") or "chat")
        _caps = _CAP_STEPS.get(_gt, ("local_knowledge_retrieve",))
        for _cap in _caps:
            if len(_steps) >= 4:
                break
            _step_n += 1
            _steps.append({
                "step_id": f"s{_step_n}",
                "goal_id": _gid,
                "capability_id": _cap,
                "provider": _PROVIDERS.get(_cap, ""),
                "params": {"goal_id": _gid,
                           "query_hint": _clip(_g.get("statement"), 200)},
                "preconditions": [],
                "read_only": True,
                "timeout_ms": 2000,
                "expected_evidence": _cap,
                "on_failure": "fallback_truthful_gap",
                "max_attempts": 1,
            })
        if len(_steps) >= 4:
            break
    if not _steps:
        return None
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_id": f"cp_{_fid}",
        "frame_id": _fid,
        "status": "shadow_ready",
        "steps": _steps,
    }


def capability_plan_digest(plan: dict | None, max_len: int = 200) -> str:
    """trace 摘要：仅 plan_id/status/step_ids+capability_ids；≤200 字符。"""
    if not isinstance(plan, dict):
        return ""
    _d = {
        "plan_id": _clip(plan.get("plan_id"), 40),
        "status": _clip(plan.get("status"), 20),
        "steps": [{"step_id": _clip(s.get("step_id"), 4),
                   "goal_id": _clip(s.get("goal_id"), 4),
                   "capability_id": _clip(s.get("capability_id"), 36)}
                  for s in (plan.get("steps") or [])[:4] if isinstance(s, dict)],
    }
    return json.dumps(_d, ensure_ascii=False, separators=(",", ":"))[:max(1, int(max_len))]


def _m49408_clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        _n = int(value)
    except (TypeError, ValueError, OverflowError) as _e:
        _LOG.debug("capability_plan clamp invalid: %s", type(_e).__name__)
        return default
    return max(lo, min(hi, _n))


def _m49408_step_evidence_ids(capability_id: str, evidence: list[dict]) -> list[str]:
    _ids: list[str] = []
    for _i, _item in enumerate(evidence):
        _raw = _item.get("id") if isinstance(_item, dict) else None
        if _raw is None or _raw == "":
            _ids.append(f"{capability_id}:{_i}")
        else:
            _ids.append(str(_raw))
    return _ids


def execute_readonly_plan(plan: dict, *, providers: dict[str, Any] | None = None,
                          context: dict | None = None, max_steps: int = 4) -> dict:
    """★493.408 WP-C2：CapabilityPlan 纯只读执行器（不写盘/不联网/不起线程/不调模型）。

    - 仅执行 read_only is True 且非 external_search/tool_execute 的步骤；
    - provider 由调用方注入（capability_id -> callable() -> list[dict]），缺失记诚实缺口；
    - 不修改传入 plan；provider 异常/超时均收敛为状态+gap，不外抛。
    """
    _ok, _why = validate_capability_plan(plan)
    if not _ok:
        _pid = ""
        if isinstance(plan, dict) and isinstance(plan.get("plan_id"), str):
            _pid = plan["plan_id"]
        return {
            "plan_id": _pid,
            "status": "invalid_plan",
            "steps": [],
            "evidence_ids": [],
            "truthful_gaps": [_why],
            "external_unverified": False,
            "elapsed_ms": 0.0,
        }
    _t_all = time.perf_counter()
    _providers = providers if isinstance(providers, dict) else {}
    _ctx = context if isinstance(context, dict) else {}
    _max_steps = _m49408_clamp_int(max_steps, 1, 4, 4)
    _plan_steps = plan.get("steps") or []
    _active = list(_plan_steps[:_max_steps])
    _truncated = max(0, len(_plan_steps) - len(_active))
    _top_gaps: list[str] = []
    if _truncated:
        _top_gaps.append(f"max_steps_truncated:{_truncated}")
    _steps_out: list[dict] = []
    _aborted = False
    _any_ok = False
    _all_ok = True
    for _step in _active:
        _sid = str(_step.get("step_id") or "")
        _cap = str(_step.get("capability_id") or "")
        if _aborted:
            _steps_out.append({
                "step_id": _sid, "capability_id": _cap, "status": "skipped_abort",
                "evidence": [], "evidence_ids": [], "gap": "",
                "elapsed_ms": 0.0, "external_unverified": False,
            })
            continue
        _t_step = time.perf_counter()
        _evidence: list[dict] = []
        _eids: list[str] = []
        _gap = ""
        _status = ""
        _read_only = _step.get("read_only") is True
        if (not _read_only) or _cap in ("external_search", "tool_execute"):
            _status = "blocked_not_allowed"
            _gap = "read_only_required"
        else:
            _pre = _step.get("preconditions")
            _pre_ok = True
            _bad_tok = ""
            if isinstance(_pre, list):
                for _tok in _pre:
                    _t = _tok if isinstance(_tok, str) else str(_tok)
                    if not _ctx.get(_t):
                        _pre_ok = False
                        _bad_tok = _t
                        break
            if not _pre_ok:
                _status = "precondition_failed"
                _gap = f"precondition:{_bad_tok}"
            else:
                _prov = _providers.get(_cap)
                if not callable(_prov):
                    _status = "truthful_gap"
                    _gap = "provider_missing"
                else:
                    _t_prov = time.perf_counter()
                    _raw = None
                    _raised = False
                    try:
                        _raw = _prov()
                    except Exception as _e_prov:
                        _LOG.debug("execute_readonly_plan provider %s failed: %s",
                                   _cap, type(_e_prov).__name__)
                        _status = "failed"
                        _gap = f"provider_error:{type(_e_prov).__name__}"
                        _raised = True
                    if not _raised:
                        _prov_elapsed_ms = (time.perf_counter() - _t_prov) * 1000.0
                        _valid: list[dict] = []
                        if isinstance(_raw, list):
                            _valid = [x for x in _raw if isinstance(x, dict)]
                        if _valid:
                            _evidence = _valid
                            _eids = _m49408_step_evidence_ids(_cap, _evidence)
                        _timeout_ms = _m49408_clamp_int(
                            _step.get("timeout_ms"), 1, 5000, 2000)
                        if _prov_elapsed_ms > _timeout_ms:
                            _status = "timeout"
                            _gap = "timeout"
                        elif _valid:
                            _status = "ok"
                        else:
                            _status = "truthful_gap"
                            _gap = "empty_evidence"
        _on_failure = _step.get("on_failure")
        if _on_failure not in ON_FAILURE:
            _on_failure = "skip_step"
        if _status != "ok":
            if _on_failure == "fallback_truthful_gap" and _status in ("failed", "timeout"):
                _status = "truthful_gap"
            elif _on_failure == "abort":
                _aborted = True
        _elapsed_step = round((time.perf_counter() - _t_step) * 1000.0, 3)
        _step_unverified = any(
            isinstance(_x, dict) and _x.get("external_unverified") is True
            for _x in _evidence)
        _steps_out.append({
            "step_id": _sid,
            "capability_id": _cap,
            "status": _status,
            "evidence": _evidence,
            "evidence_ids": _eids,
            "gap": _gap,
            "elapsed_ms": _elapsed_step,
            "external_unverified": bool(_step_unverified),
        })
        if _gap:
            _top_gaps.append(_gap)
        if _status == "ok":
            _any_ok = True
        else:
            _all_ok = False
    if _aborted:
        _total_status = "aborted"
    elif _all_ok:
        _total_status = "ok"
    elif _any_ok:
        _total_status = "partial"
    else:
        _total_status = "all_gap"
    _all_eids: list[str] = []
    for _s in _steps_out:
        _all_eids.extend(_s.get("evidence_ids") or [])
    _top_unverified = any(bool(_s.get("external_unverified")) for _s in _steps_out)
    return {
        "plan_id": str(plan.get("plan_id") or ""),
        "status": _total_status,
        "steps": _steps_out,
        "evidence_ids": _all_eids,
        "truthful_gaps": _top_gaps,
        "external_unverified": bool(_top_unverified),
        "elapsed_ms": round((time.perf_counter() - _t_all) * 1000.0, 3),
    }
