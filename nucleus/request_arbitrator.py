# -*- coding: utf-8 -*-
"""493.403 WP-A：RequestArbitrator 影子仲裁纯函数/只读登记（不插真实前置、不拦截）。"""
from __future__ import annotations

import json
import logging
import math
import threading
from typing import Any

_LOG = logging.getLogger(__name__)
SCHEMA_VERSION = "request_arbitrator_v1"
#: ★493.403 现行 PulseInnerWorld._ir_run_detectors 实际数组顺序（含非数值单调 44→42→44，
#: 仅由数组先后 tie-break）；WP-A 不启用 R3-2，终稿 75/85 不得改此表现行链。
CURRENT_DETECTOR_CHAIN = (
    (101, "simple_query_local"),
    (100.5, "complaint_correction"),
    (100, "pure_emotion"),
    (95, "force_deep_think"),
    (93, "multi_step_task"),
    (92, "multi_branch_think"),
    (91, "branch_expand_request"),
    (90, "health_check"),
    (85, "deep_review_report"),
    (80, "meta_cognitive_report"),
    (75, "long_term_evolution"),
    (70, "rule_reason"),
    (65, "experience_route"),
    (60, "conflict_exclusive"),
    (55, "file_analysis"),
    (50, "code_call_chain"),
    (48, "simple_logic"),
    (44, "composite_logic"),
    (42, "symbolic_reason"),
    (44, "cognitive_operator"),
)
CURRENT_ORDER_NAMES = tuple(name for _, name in CURRENT_DETECTOR_CHAIN)
_DIALOG_RESOLVED_TARGETS = ("last_turn.answer_preview", "last_turn.finished")
_SHADOW_LOCK = threading.Lock()
_SHADOW_STORE: dict[str, dict] = {}
_SHADOW_MAX = 256


def current_detector_order() -> list[tuple]:
    """返回现行 detector 数组 (priority, name) 副本；只读，不改主链。"""
    return list(CURRENT_DETECTOR_CHAIN)


def remember_shadow(cid: str, *, frame: dict | None = None, view: dict | None = None,
                    plan_digest: str | None = None) -> None:
    """同进程只读影子暂存（供 Semantic/Cortex 上游值给 InnerWorld 仲裁旁路，不落盘、有界）。"""
    _cid = str(cid or "")
    if not _cid:
        return
    try:
        with _SHADOW_LOCK:
            _slot = dict(_SHADOW_STORE.get(_cid) or {})
            if isinstance(frame, dict):
                _slot["frame"] = frame
            if isinstance(view, dict):
                _slot["view"] = view
            if isinstance(plan_digest, str):
                _slot["plan_digest"] = plan_digest
            _SHADOW_STORE[_cid] = _slot
            if len(_SHADOW_STORE) > _SHADOW_MAX:
                for _k in list(_SHADOW_STORE)[:len(_SHADOW_STORE) - _SHADOW_MAX]:
                    _SHADOW_STORE.pop(_k, None)
    except Exception as _erem:
        _LOG.debug("request_arbitrator remember fail: %s", type(_erem).__name__)
        return


def get_shadow(cid: str) -> dict:
    try:
        with _SHADOW_LOCK:
            return dict(_SHADOW_STORE.get(str(cid or "")) or {})
    except Exception as _eget:
        _LOG.debug("request_arbitrator get fail: %s", type(_eget).__name__)
        return {}


def clear_shadow() -> None:
    try:
        with _SHADOW_LOCK:
            _SHADOW_STORE.clear()
    except Exception as _eclr:
        _LOG.debug("request_arbitrator clear fail: %s", type(_eclr).__name__)


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def _dialogue_state_meta_hit(frame: dict, view: dict | None) -> tuple[bool, str]:
    if not isinstance(frame, dict) or frame.get("speech_act") != "followup":
        return False, ""
    _refs = frame.get("context_refs")
    if not isinstance(_refs, list):
        return False, ""
    for _r in _refs:
        if not isinstance(_r, dict):
            continue
        _to = str(_r.get("resolved_to") or "")
        if _to in _DIALOG_RESOLVED_TARGETS:
            return True, _to
    return False, ""


def _clip_reason(item: Any) -> str:
    if isinstance(item, dict):
        _r = {str(k)[:20]: _clip(v, 30) for k, v in list(item.items())[:4]}
        _js = json.dumps(_r, ensure_ascii=False, separators=(",", ":"))
        if len(_js) <= 100:
            return _js
    return _clip(item, 100)


def validate_request_arbitration(arb: Any) -> tuple[bool, str]:
    if not isinstance(arb, dict):
        return False, "not_dict"
    for k in ("schema_version", "would_handler", "handled_by", "shadow",
              "reasons", "rejected_candidates"):
        if k not in arb:
            return False, f"missing:{k}"
    if arb.get("schema_version") != SCHEMA_VERSION:
        return False, "schema_version"
    if not isinstance(arb.get("would_handler"), str) or not isinstance(arb.get("handled_by"), str):
        return False, "handler"
    if arb.get("shadow") is not True:
        return False, "shadow"
    if not isinstance(arb.get("reasons"), list) or not isinstance(arb.get("rejected_candidates"), list):
        return False, "reasons_type"
    if len(arb.get("reasons") or []) > 8 or len(arb.get("rejected_candidates") or []) > 8:
        return False, "reasons_len"
    if any(len(_clip_reason(x)) > 100 for x in arb.get("reasons") or []):
        return False, "reason_len"
    if any(len(_clip(x, 100)) > 100 or not isinstance(x, str) for x in arb.get("rejected_candidates") or []):
        return False, "rejected_type"
    return True, ""


def _winner_from_candidates(frame: dict, candidates: Any) -> tuple[str, list]:
    """按现行数组顺序（非数值强制排序，按数组先后 tie-break）选 matched winner。"""
    _by_name: dict[str, list] = {}
    _raw = candidates if isinstance(candidates, list) else []
    for _i, _c in enumerate(_raw):
        if isinstance(_c, dict):
            _nm = str(_c.get("name") or _c.get("detector") or _c.get("handler") or "")
            _matched = bool(_c.get("matched", True))
        elif isinstance(_c, (list, tuple)) and len(_c) >= 1:
            _nm = str(_c[-1])
            _matched = bool(_c[0].get("matched", True)) if isinstance(_c[0], dict) else _c[0] is not False
        else:
            _nm = str(_c)
            _matched = True
        if _nm:
            _by_name.setdefault(_nm, []).append(_matched)
    for _pri, _name in CURRENT_DETECTOR_CHAIN:
        for _m in _by_name.get(_name, []):
            if _m:
                return _name, []
    return "", []


def arbitrate_request(frame: dict | None, dialogue_view: dict | None = None, *,
                      detector_candidates: Any = None,
                      candidates: Any = None,
                      current_chain: Any = None) -> dict:
    """纯函数影子仲裁：输出 would_handler/handled_by/shadow/reasons/rejected_candidates。

    WP-A：dialogue_state_query 仅影子标签（SpeechAct.followup +
    context_refs.resolved_to ∈ {last_turn.answer_preview, last_turn.finished}）；
    不插前置、不拦截、不改 detector 数组或真实返回值。
    """
    _frame = frame if isinstance(frame, dict) else {}
    _view = dialogue_view if isinstance(dialogue_view, dict) else None
    _hit, _resolved = _dialogue_state_meta_hit(_frame, _view)
    _reasons = []
    _rejected = []
    if _hit:
        _reasons.append(_clip_reason({
            "priority": 0, "rule": "dialogue_state_meta",
            "matched": f"resolved_to={_resolved}"}))
        _rejected = ["simple_query_local", "force_deep_think", "simple_logic"]
        return {
            "schema_version": SCHEMA_VERSION,
            "would_handler": "dialogue_state_query",
            "handled_by": "dialogue_state_query",
            "shadow": True,
            "reasons": _reasons,
            "rejected_candidates": _rejected,
        }
    # 非对话态：按现行数组顺序做候选影子预测（不调用 detector、不改变任何分支）
    _cands = detector_candidates if detector_candidates is not None else candidates
    _winner, _ = _winner_from_candidates(_frame, _cands)
    _handler = _winner or str((_frame.get("compat") or {}).get("suggested_method") or "")
    if _frame.get("speech_act") == "followup":
        _reasons.append(_clip_reason({
            "rule": "dialogue_state_meta_not_matched",
            "detail": "followup without last_turn refs"}))
    if isinstance(_cands, list) and _winner:
        for _c in _cands:
            _nm = (str(_c.get("name") or _c.get("detector") or "") if isinstance(_c, dict)
                   else (_c[-1] if isinstance(_c, (list, tuple)) else str(_c)))
            if _nm and _nm != _winner and len(_rejected) < 8:
                _rejected.append(_clip(_nm, 100))
    return {
        "schema_version": SCHEMA_VERSION,
        "would_handler": _handler,
        "handled_by": _handler,
        "shadow": True,
        "reasons": _reasons,
        "rejected_candidates": _rejected,
    }


# 兼容别名（便于测试/后续 WP-B 调用）
build_request_arbitration = arbitrate_request
shadow_arbitrate = arbitrate_request
