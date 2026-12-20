# -*- coding: utf-8 -*-
"""493.397 R0：语义 ALL 协助影子提案契约（纯函数，标准库 only）。

边界：
- 不 import config / 生产启动链 / 器官 / 网络；不读写文件、不调 LLM；
- 仅字段级提案 + 模拟仲裁（would_apply 只读影子），不消费、不改本地决策；
- external_unverified 恒为 True，防伪造成 False。
"""
from __future__ import annotations

import logging as _logging
import math as _math
import time as _time
from dataclasses import dataclass
from typing import Any, Iterable, Literal

_LOG = _logging.getLogger(__name__)

SCHEMA_VERSION = "m493395_r0_v1"
STAGE_SEMANTIC = "semantic_correction"
STAGE_OP_ALLOWLIST = {
    "semantic_correction": frozenset({
        "slots_add", "intent_candidates_add", "confidence_range_suggest",
        "method_suggestion", "path_suggestion"}),
    "evidence_suggestion": frozenset({"query_plan_suggest", "evidence_refs_add"}),
    "draft_alternative": frozenset({"alternative_draft", "quality_diff"}),
    "review_note": frozenset({"issue_list", "revision_suggest", "evidence_ref"}),
}
REJECT_REASONS = (
    "op_not_allowed_for_stage",
    "local_evidence_contradicts",
    "exceeds_max_proposals",
    "evidence_refs_not_found",
    "external_source_unverified",
    "would_override_final_answer",
    "would_write_memory_or_ontology",
    "intent_not_in_enum",
    "method_not_in_enum",
    "paths_not_whitelisted",
    "confidence_out_of_range",
    "constant_output_intercepted",
    "R0_shadow_only",
)
ALLOWED_PATH_PREFIXES = ("/自我", "/知识")
MAX_PATHS = 3
MAX_PROPOSAL_TEXT = 200

_FIXED_FIELDS = (
    "schema_version", "stage", "target", "correlation_id", "ts",
    "local_value_before", "proposal", "evidence_refs", "confidence",
    "external_unverified", "provider", "model", "prompt_hash",
    "applied", "reject_reason", "lesson_id",
)


def _clip(value: Any, limit: int) -> str:
    if value is None:
        return ""
    return str(value)[:limit]


def _finite_num(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and _math.isfinite(float(v)))


def _valid_path(p: Any) -> bool:
    if not isinstance(p, str) or not p or len(p) > 120:
        return False
    if ".." in p:
        return False
    return (p == "/自我" or p.startswith("/自我/")
            or p == "/知识" or p.startswith("/知识/"))


@dataclass
class ALLAssistanceProposal:
    schema_version: str
    stage: str
    target: str
    correlation_id: str
    ts: float
    local_value_before: dict
    proposal: dict
    evidence_refs: list
    confidence: float | None
    external_unverified: Literal[True] = True
    provider: str = ""
    model: str = ""
    prompt_hash: str = ""
    applied: bool = False
    reject_reason: str = ""
    lesson_id: str = ""

    def __post_init__(self):
        if self.external_unverified is not True:
            raise ValueError("external_unverified must be True")

    def proposal_to_dict(self) -> dict:
        if self.external_unverified is not True:
            raise ValueError("external_unverified must be True")
        return {
            "schema_version": self.schema_version,
            "stage": self.stage,
            "target": self.target,
            "correlation_id": self.correlation_id,
            "ts": self.ts,
            "local_value_before": self.local_value_before,
            "proposal": self.proposal,
            "evidence_refs": self.evidence_refs,
            "confidence": self.confidence,
            "external_unverified": True,
            "provider": self.provider,
            "model": self.model,
            "prompt_hash": self.prompt_hash,
            "applied": self.applied,
            "reject_reason": self.reject_reason,
            "lesson_id": self.lesson_id,
        }


def build_semantic_proposal(
    *,
    correlation_id: str,
    local_value_before: dict,
    llm_result: dict | None,
    provider: str = "lung.analyze_semantics",
    model: str = "",
    prompt_hash: str = "",
    now: float | None = None,
) -> dict | None:
    """从 LLM 原始结果构造 R0 字段级影子提案；llm_result 非 dict 返回 None。"""
    if not isinstance(llm_result, dict):
        return None
    _lv = local_value_before if isinstance(local_value_before, dict) else {}
    _paths = _lv.get("paths")
    _paths_out = [str(x)[:120] for x in _paths] if isinstance(_paths, (list, tuple)) else []
    _conf_before = _lv.get("confidence")
    if not _finite_num(_conf_before):
        _conf_before = None
    _local_before = {
        "intent": _clip(_lv.get("intent"), 200),
        "method": _clip(_lv.get("method"), 200),
        "paths": _paths_out,
        "confidence": (float(_conf_before) if _conf_before is not None else None),
    }
    _proposal: dict[str, Any] = {}
    _li = llm_result.get("intent")
    if _li is not None and _li != "" and str(_li).strip():
        _lc = llm_result.get("confidence")
        _lc_out = float(_lc) if _finite_num(_lc) else None
        _proposal["intent_candidates_add"] = [{"intent": _clip(_li, MAX_PROPOSAL_TEXT),
                                               "confidence": _lc_out}]
    _lm = llm_result.get("method")
    if isinstance(_lm, str) and _lm.strip():
        _proposal["method_suggestion"] = {"method": _lm[:MAX_PROPOSAL_TEXT]}
    # ★493.397补正：paths 显式存在时不得静默省略非法类型/截断前超长；机器标记留痕（不存原文）
    if "paths" in llm_result:
        _lp = llm_result.get("paths")
        if isinstance(_lp, list):
            if len(_lp) > 0:
                _ps = {"paths": [_clip(x, 120) for x in list(_lp)[:MAX_PATHS]]}
                if len(_lp) > MAX_PATHS:
                    # 原有 >3 路径拒绝行为保持
                    _ps["overflow"] = True
                if any((not isinstance(x, str)) for x in _lp):
                    _ps["invalid_element"] = True
                if any(isinstance(x, str) and len(x) > 120 for x in _lp):
                    # 截断前原始长度 >120：留机器可读标记，仲裁拒收；不保存超长原文
                    _ps["oversize"] = True
                _proposal["path_suggestion"] = _ps
        else:
            # 显式 paths 非 list（str/dict/int/None 等）→ 留标记供仲裁 paths_not_whitelisted
            _proposal["path_suggestion"] = {
                "paths": [], "invalid_type": True}
    _conf = llm_result.get("confidence")
    _conf_out = float(_conf) if _finite_num(_conf) else None
    _obj = ALLAssistanceProposal(
        schema_version=SCHEMA_VERSION,
        stage=STAGE_SEMANTIC,
        target="PulseSemanticComprehension",
        correlation_id=_clip(correlation_id, 80),
        ts=float(now if now is not None else _time.time()),
        local_value_before=_local_before,
        proposal=_proposal,
        evidence_refs=[],
        confidence=_conf_out,
        external_unverified=True,
        provider=_clip(provider, 80),
        model=_clip(model, 80),
        prompt_hash=_clip(prompt_hash, 64),
        applied=False,
        reject_reason="",
        lesson_id="",
    )
    return _obj.proposal_to_dict()


def validate_proposal_shape(proposal: Any) -> tuple[bool, str]:
    """契约形状校验；external_unverified 非 True 单独拒绝，其余非法归 op_not_allowed_for_stage。"""
    if not isinstance(proposal, dict):
        return False, "op_not_allowed_for_stage"
    if proposal.get("external_unverified") is not True:
        return False, "external_source_unverified"
    if set(proposal.keys()) != set(_FIXED_FIELDS):
        return False, "op_not_allowed_for_stage"
    _stage = proposal.get("stage")
    if _stage not in STAGE_OP_ALLOWLIST:
        return False, "op_not_allowed_for_stage"
    _ops = proposal.get("proposal")
    if not isinstance(_ops, dict):
        return False, "op_not_allowed_for_stage"
    _allowed = STAGE_OP_ALLOWLIST[_stage]
    if any(str(k) not in _allowed for k in _ops):
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("schema_version"), str):
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("target"), str):
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("correlation_id"), str):
        return False, "op_not_allowed_for_stage"
    if not _finite_num(proposal.get("ts")):
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("local_value_before"), dict):
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("evidence_refs"), list):
        return False, "op_not_allowed_for_stage"
    if proposal.get("applied") is not False:
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("reject_reason"), str):
        return False, "op_not_allowed_for_stage"
    if not isinstance(proposal.get("lesson_id"), str):
        return False, "op_not_allowed_for_stage"
    for _k in ("provider", "model", "prompt_hash"):
        if not isinstance(proposal.get(_k), str):
            return False, "op_not_allowed_for_stage"
    return True, ""


def _enum_strings(enum: Any) -> tuple[str, ...]:
    if isinstance(enum, (str, bytes)):
        return ()
    try:
        _vals = list(enum)
    except Exception as _e_enum:
        _LOG.debug("contract enum coerce failed: %s", type(_e_enum).__name__)
        return ()
    return tuple(x for x in _vals if isinstance(x, str))


def arbitrate_semantic_proposal(
    proposal: dict,
    *,
    intent_enum: Iterable[str],
    method_enum: Iterable[str],
) -> tuple[bool, str]:
    """R0 模拟仲裁（纯校验，不消费）：按固定顺序返回 (would_apply, reject_reason)。"""
    _ok_shape, _why_shape = validate_proposal_shape(proposal)
    if not _ok_shape:
        return False, str(_why_shape)
    if proposal.get("stage") != STAGE_SEMANTIC:
        return False, "op_not_allowed_for_stage"
    _intent_set = set(_enum_strings(intent_enum))
    _method_set = set(_enum_strings(method_enum))
    _ops = proposal.get("proposal") or {}
    _allowed = STAGE_OP_ALLOWLIST[STAGE_SEMANTIC]
    if any(str(k) not in _allowed for k in _ops):
        return False, "op_not_allowed_for_stage"
    # 1) intent
    _ic = _ops.get("intent_candidates_add")
    if _ic is not None:
        if not isinstance(_ic, list):
            return False, "intent_not_in_enum"
        for _item in _ic:
            if not isinstance(_item, dict):
                return False, "intent_not_in_enum"
            _it = _item.get("intent")
            if _it is None or _it == "":
                continue
            if not isinstance(_it, str) or _it not in _intent_set:
                return False, "intent_not_in_enum"
    # 2) method
    _ms = _ops.get("method_suggestion")
    if _ms is not None:
        if not isinstance(_ms, dict):
            return False, "method_not_in_enum"
        _mv = _ms.get("method")
        if _mv is not None and _mv != "":
            if not isinstance(_mv, str) or _mv not in _method_set:
                return False, "method_not_in_enum"
    # 3) paths
    if "path_suggestion" in _ops:
        _ps = _ops.get("path_suggestion")
        _pvals = _ps.get("paths") if isinstance(_ps, dict) else None
        if (not isinstance(_pvals, list) or len(_pvals) > MAX_PATHS
                or not isinstance(_ps, dict)
                or _ps.get("overflow") is True or _ps.get("oversize") is True
                or _ps.get("invalid_type") is True or _ps.get("invalid_element") is True
                or any(not _valid_path(x) for x in _pvals)):
            return False, "paths_not_whitelisted"
    # 4) confidence
    _conf = proposal.get("confidence")
    if _conf is not None:
        if (isinstance(_conf, bool) or not isinstance(_conf, (int, float))
                or not _math.isfinite(float(_conf))
                or float(_conf) < 0.0 or float(_conf) > 1.0):
            return False, "confidence_out_of_range"
    return True, ""
