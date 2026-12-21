# -*- coding: utf-8 -*-
"""493.403 WP-A：RequestArbitrator 影子仲裁纯函数/只读登记（不插真实前置、不拦截）。"""
from __future__ import annotations

import hashlib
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
#: ★493.407 WP-C1 R3-2 终版优先级（仅 ENABLE_M49401_DETECTOR_PRIORITY_ADJUST=True 生效；
#: 唯一数字，数组先后即 tie-break；旧 CURRENT_DETECTOR_CHAIN 保持不变供 WP-A 旧测）。
R3_2_DETECTOR_CHAIN = (
    (101, "simple_query_local"),
    (100.5, "complaint_correction"),
    (100, "pure_emotion"),
    (93, "multi_step_task"),
    (92, "multi_branch_think"),
    (91, "branch_expand_request"),
    (90, "health_check"),
    (85, "deep_review_report"),
    (85, "meta_cognitive_report"),
    (75, "force_deep_think"),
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
_DIALOG_RESOLVED_TARGETS = ("last_turn.answer_preview", "last_turn.finished")
_SHADOW_LOCK = threading.Lock()
_SHADOW_STORE: dict[str, dict] = {}
_SHADOW_MAX = 256


def consume_bucket_hit(cid: str, pct: Any, salt: Any = "m49401_consume") -> bool:
    """★493.406 WP-B 唯一灰度分桶纯函数（Semantic 与 InnerWorld 同源调用）。

    规则：int(md5(f"{salt}|{cid}").encode("utf-8").hexdigest()[:8],16) % 100 < clamp(pct)；
    空 cid/非法 pct≤0→False；pct≥100→True；同 cid/salt 稳定。
    """
    _cid = str(cid or "")
    if not _cid:
        return False
    if isinstance(pct, bool):
        return False
    try:
        _pct = int(pct)
    except (TypeError, ValueError) as _eb406:
        _LOG.debug("consume_bucket_hit invalid pct: %s", type(_eb406).__name__)
        _pct = 0
    if _pct <= 0:
        return False
    if _pct >= 100:
        return True
    _salt_s = "" if salt is None else str(salt)
    _h = hashlib.md5(f"{_salt_s}|{_cid}".encode("utf-8")).hexdigest()[:8]
    return (int(_h, 16) % 100) < _pct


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
    """严格命中：SpeechAct.followup + context_refs.resolved_to ∈ View 已验证字段。"""
    if not isinstance(frame, dict) or frame.get("speech_act") != "followup":
        return False, ""
    _refs = frame.get("context_refs")
    if not isinstance(_refs, list):
        _refs = []
    for _r in _refs:
        if not isinstance(_r, dict):
            continue
        _to = str(_r.get("resolved_to") or "")
        if _to in _DIALOG_RESOLVED_TARGETS:
            return True, _to
    return False, ""


def _diag_with_view_refs(frame: dict, view: dict | None) -> tuple[dict, str]:
    """★493.403补正 B2：从同 cid 已验证 View 为影子帧派生 context_refs（只改影子副本）。"""
    if not isinstance(frame, dict) or frame.get("speech_act") != "followup":
        return frame, ""
    if _dialogue_state_meta_hit(frame, view)[0]:
        return frame, ""
    if not isinstance(view, dict) or not isinstance(view.get("last_turn"), dict) or not view["last_turn"]:
        return frame, ""
    _lt = view["last_turn"]
    _refs = []
    if isinstance(frame.get("context_refs"), list):
        _refs = [dict(x) for x in frame["context_refs"] if isinstance(x, dict)]
    _have = {str(r.get("resolved_to") or "") for r in _refs}
    _derived = ""
    if _lt.get("answer_preview") and "last_turn.answer_preview" not in _have:
        _refs.append({"ref_type": "previous_answer",
                      "resolved_to": "last_turn.answer_preview", "confidence": 0.8})
        _derived = "last_turn.answer_preview"
    if "last_turn.finished" not in _have and isinstance(_lt.get("finished"), bool):
        _refs.append({"ref_type": "current_task",
                      "resolved_to": "last_turn.finished", "confidence": 0.8})
        _derived = _derived or "last_turn.finished"
    _copy = dict(frame)
    _copy["context_refs"] = _refs[:3]
    return _copy, _derived


def _clip_reason(item: Any) -> str:
    if isinstance(item, dict):
        _r = {str(k)[:20]: _clip(v, 30) for k, v in list(item.items())[:4]}
        _js = json.dumps(_r, ensure_ascii=False, separators=(",", ":"))
        if len(_js) <= 100:
            return _js
    return _clip(item, 100)


def _candidate_entries(candidates: Any) -> list[dict]:
    _out = []
    if not isinstance(candidates, list):
        return _out
    for _c in candidates:
        if isinstance(_c, dict):
            _nm = str(_c.get("name") or _c.get("detector") or _c.get("handler") or "")
            _m = bool(_c.get("matched", False))
        elif isinstance(_c, (list, tuple)) and len(_c) >= 2:
            _nm = str(_c[-1]); _m = bool(_c[0]) if _c[0] is not False else False
        else:
            _nm = str(_c); _m = False
        if _nm:
            _out.append({"name": _nm, "matched": _m})
    return _out


def _winner_and_rejected(candidates: Any, current_chain: Any = None) -> tuple[str, list]:
    """按指定/现行数组先后（含 44→42→44 原序）选 matched winner；rejected=未命中前序，≤8。"""
    _chain = current_chain if isinstance(current_chain, (list, tuple)) and current_chain \
        else CURRENT_DETECTOR_CHAIN
    _chain_names = {str(nm) for _, nm in _chain if isinstance(nm, str)}
    _entries = _candidate_entries(candidates)
    if not _entries:
        return "", []
    _by_name: dict[str, list] = {}
    for _e in _entries:
        _by_name.setdefault(_e["name"], []).append(_e["matched"])
    _winner = ""
    for _pri, _name in _chain:
        if any(_by_name.get(str(_name), [])):
            _winner = str(_name)
            break
    if not _winner:
        # 非指定链名称的 matched 候选（测试扩展）：按输入顺序兜底
        for _e in _entries:
            if _e["matched"] and _e["name"] not in _chain_names:
                _winner = _e["name"]
                break
    _rejected = []
    for _e in _entries:
        if _e["name"] == _winner:
            break
        if not _e["matched"] and _e["name"] not in _rejected:
            _rejected.append(_e["name"])
        if len(_rejected) >= 8:
            break
    return _winner, _rejected


def validate_request_arbitration(arb: Any) -> tuple[bool, str]:
    if not isinstance(arb, dict):
        return False, "not_dict"
    _allowed = {"schema_version", "would_handler", "handled_by", "shadow",
                "reasons", "rejected_candidates"}
    if any(k not in _allowed for k in arb):
        return False, "additionalProperties"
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
    if any((not isinstance(x, str)) or len(x) > 100 for x in arb.get("rejected_candidates") or []):
        return False, "rejected_type"
    return True, ""


def arbitrate_request(frame: dict | None, dialogue_view: dict | None = None, *,
                      detector_candidates: Any = None,
                      candidates: Any = None,
                      current_chain: Any = None) -> dict:
    """纯函数影子仲裁：真实候选结果对照；无候选命中→none（绝不回退分类方法名）。"""
    _frame = frame if isinstance(frame, dict) else {}
    _view = dialogue_view if isinstance(dialogue_view, dict) else None
    _eff_frame, _derived_ref = _diag_with_view_refs(_frame, _view)
    _hit, _resolved = _dialogue_state_meta_hit(_eff_frame, _view)
    _reasons = []
    _rejected = []
    if _hit:
        if _derived_ref:
            _reasons.append(_clip_reason({
                "priority": 0, "rule": "dialogue_state_meta",
                "matched": f"view_derived:{_derived_ref}"}))
        else:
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
    # 非对话态：只按实际执行候选/纯预测对照；无命中写 "none"，不回退 compat.suggested_method
    _cands = detector_candidates if detector_candidates is not None else candidates
    _winner, _rejected_list = _winner_and_rejected(_cands, current_chain=current_chain)
    if _winner:
        _reasons.append(_clip_reason({
            "rule": "detector_winner", "winner": _winner,
            "matched_in": str(_winner)}))
        return {
            "schema_version": SCHEMA_VERSION,
            "would_handler": _winner,
            "handled_by": _winner,
            "shadow": True,
            "reasons": _reasons,
            "rejected_candidates": _rejected_list[:8],
        }
    # 没有任何 detector 命中（或未提供候选）：明确未命中标记，继续后续链
    _reasons.append(_clip_reason({
        "rule": "no_detector_matched", "detail": "continue_current_chain"}))
    return {
        "schema_version": SCHEMA_VERSION,
        "would_handler": "none",
        "handled_by": "none",
        "shadow": True,
        "reasons": _reasons,
        "rejected_candidates": _rejected_list[:8],
    }


# 兼容别名（便于测试/后续 WP-B 调用）
build_request_arbitration = arbitrate_request
shadow_arbitrate = arbitrate_request
