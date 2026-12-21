# -*- coding: utf-8 -*-
"""493.403 WP-A：CapabilityPlan 影子计划（纯函数，不调用 provider/工具/网络/读盘）。"""
from __future__ import annotations

import json
import math
from typing import Any

SCHEMA_VERSION = "capability_plan_v1"
CAPABILITY_IDS = ("local_knowledge_retrieve", "external_search", "dialogue_state_query",
                  "code_learning_stats", "self_awareness", "legs_learn_log",
                  "experience_retrieve", "tool_execute")
ON_FAILURE = ("abort", "skip_step", "fallback_truthful_gap")
_PROVIDERS = {
    "local_knowledge_retrieve": "PulseKnowledgeRetriever.py:117",
    "external_search": "PulseController.py:4247+SearchIntentClassifier.py:57",
    "dialogue_state_query": "DialogueStateView (PulseCortex._m345_dialog_ctx)",
    "code_learning_stats": "PulseCortex._maybe_append_self_state:570",
    "self_awareness": "PulseInnerWorld._generate_self_awareness_snapshot:15539",
    "legs_learn_log": "PulseLegs._write_learn_log:1708 (WP-C 查；WP-A 仅计划项)",
    "experience_retrieve": "PulseInnerWorld._m269_lookup_experience",
    "tool_execute": "ToolRegistry.execute",
}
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
