# -*- coding: utf-8 -*-
"""493.403 WP-A：SemanticFrame v2 纯函数契约（标准库 only，无 LLM/网络/落盘）。"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from typing import Any

from nucleus._silent_except import silent_exc

_LOG = logging.getLogger(__name__)
SCHEMA_VERSION = "semantic_frame_v2"
#: ★493.434 A164 WP-0：v2.1 版本化契约（additive，不静默塞进 v2；v2 旧帧规则保持）
SCHEMA_VERSION_V21 = "semantic_frame_v2_1"
GOAL_ACTIONS = (
    "external_search", "local_knowledge_retrieve", "dialogue_state_query",
    "self_awareness", "code_learning_stats", "legs_learn_log",
    "experience_retrieve", "tool_execute", "multi_step", "clarify",
    "respond_chat", "none",
)
SLOT_KEYS = ("time", "place", "object", "topic", "action")
INTENT_SOURCES = ("local", "llm_shadow", "human")
EXECUTOR_MODES = ("read", "search", "action")
EXECUTOR_CAPABILITY_IDS = (
    "local_knowledge_retrieve", "external_search", "dialogue_state_query",
    "code_learning_stats", "self_awareness", "legs_learn_log",
    "experience_retrieve", "tool_execute", "multi_step",
)
V21_FIELDS = ("goal_action", "slots", "intent", "executor", "confidences", "uncertainties")
UNCERTAINTY_ENUMS = (
    "low_intent_conf", "ambiguous_intent", "executor_unavailable",
    "evidence_insufficient", "multi_goal",
)
SPEECH_ACTS = ("question", "command", "correction", "followup", "chat",
               "self_review", "unknown")
GOAL_TYPES = ("learn_about", "analyze_defect", "self_status", "external_search",
              "execute_tool", "understand_code", "review_self", "chat")
ROUTE_KEYS_8 = ("身份", "关系", "知识", "代码", "状态", "创作", "规划", "分析")
METHODS_9 = ("rule_reason", "knowledge_retrieve", "cognitive_compute", "deep_think",
             "meta_cognitive_report", "multi_step_execute", "multi_branch_deep_think",
             "health_check", "self_index")
from nucleus.knowledge_paths import (
    MAX_PATH_LEN,
    MAX_PATHS,
    valid_path as _valid_path,
)
EVIDENCE_TYPES = ("local_knowledge", "code_index", "self_review", "dialogue_state",
                  "trace", "external_search", "tool_execute", "experience_pool")
RISK_FLAGS = ("followup_without_antecedent", "negation_may_false_positive",
              "self_ref_may_hit_knowledge", "multi_goal_may_trouble_dispatch",
              "relative_time_may_hit_wrong_window")
TIME_SCOPES = ("now", "past_24h", "past_7d", "past_30d", "long_term", "unspecified")
REF_TYPES = ("previous_answer", "previous_question", "continue_task", "current_task")
CAPABILITY_IDS = ("local_knowledge_retrieve", "external_search", "dialogue_state_query",
                  "code_learning_stats", "self_awareness", "legs_learn_log",
                  "experience_retrieve", "tool_execute")

_INTENT_TO_ROUTE = {
    "身份确认": "身份", "情感表达": "身份", "情感问候": "身份", "自我查询": "身份",
    "关系查询": "关系", "知识查询": "知识", "概念解释": "知识", "规则查阅": "知识",
    "一般对话": "知识", "记忆回想": "知识", "搜索获取": "知识", "追问澄清": "知识",
    "否定质疑": "知识", "技术推理": "代码", "系统命令": "状态", "状态查询": "状态",
    "健康检查": "状态", "元认知报告": "状态", "学习成长": "状态", "时间日程": "状态",
    "创造性思考": "创作", "任务执行": "规划", "请求帮助": "规划", "子代理任务": "规划",
    "深度分析": "分析", "对比分析": "分析",
}
_EVIDENCE_MAP = {
    "learn_about": ("local_knowledge", "experience_pool"),
    "analyze_defect": ("self_review", "code_index"),
    "self_status": ("self_review", "dialogue_state"),
    "external_search": ("external_search",),
    "execute_tool": ("tool_execute",),
    "understand_code": ("code_index", "local_knowledge"),
    "review_self": ("self_review", "trace"),
    "chat": ("dialogue_state",),
}
_CAP_MAP = {
    "learn_about": ("local_knowledge_retrieve", "legs_learn_log"),
    "analyze_defect": ("self_awareness", "code_learning_stats"),
    "self_status": ("self_awareness", "dialogue_state_query"),
    "external_search": ("external_search",),
    "execute_tool": ("tool_execute",),
    "understand_code": ("code_learning_stats", "local_knowledge_retrieve"),
    "review_self": ("self_awareness",),
    "chat": ("dialogue_state_query",),
}
_FRAME_ID_RE = re.compile(r"^sf_[0-9a-f]{12}$")
_GOAL_ID_RE = re.compile(r"^g[0-9]$")


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def _frame_id(cid: str, raw_text: str, now: float) -> str:
    return "sf_" + hashlib.sha256(f"{cid}|{raw_text[:500]}|{now}".encode("utf-8")).hexdigest()[:12]


def _split_goals(raw_text: str) -> list[str]:
    _txt = str(raw_text or "").strip()
    # 先剥离开头称呼，避免把“曈曈你…”当独立子句
    _txt = re.sub(r"^(?:曈曈[，,\s]*)+", "", _txt).strip()
    _parts = [p.strip(" \t\r\n，,。；;、：:") for p in re.split(
        r"[，,；;。]+|同时|并且|另外|既.+?又", _txt) if p and p.strip()]
    _parts = [p for p in _parts if p]
    return _parts[:4] if _parts else ([_txt[:300]] if _txt else [])


def _classify_goal(part: str) -> str:
    _p = str(part or "")
    if re.search(r"缺陷|哪里错|错在哪|问题出|不合理|推理逻辑|分析.*(?:缺陷|问题|逻辑)|排查|审查.*逻辑", _p):
        return "analyze_defect"
    if re.search(r"最近.*(?:学习|学)|学了什么|学习什么|学习哪些|新增.*知识|成长", _p):
        return "learn_about"
    if re.search(r"网上|搜索|查一下|最新|外部|联网|百度|谷歌", _p):
        return "external_search"
    if re.search(r"代码|函数|实现|哪个文件|怎么写的|源码", _p):
        return "understand_code"
    if re.search(r"执行|运行|工具|操作|设置|打开|关闭", _p):
        return "execute_tool"
    if re.search(r"反思|自省|审视自己|自我评估|自我检查", _p):
        return "review_self"
    if re.search(r"状态|健康|回答完了吗|答完了吗|处理完|在忙|忙不忙|进度", _p):
        return "self_status"
    return "chat"


def _speech_act(raw_text: str, intent_type: str) -> str:
    _q = str(raw_text or "")
    if re.search(r"不对|答错|说错|投诉|纠正|不正确|跑题|答非所问|重答|重新回答", _q):
        return "correction"
    if re.search(r"刚才那轮|上一轮|刚才你|你刚才|那轮回答|这轮|答完了吗|回答完了吗|那个答案|继续刚才", _q):
        return "followup"
    if re.search(r"帮我|请帮|执行|运行|打开|关闭|设置", _q) and not _q.strip().endswith(("？", "?")):
        return "command"
    if re.search(r"我.*(?:反思|自省|思维|推理|缺陷)|自我", _q) and str(intent_type) in ("元认知报告", "自我查询"):
        return "self_review"
    if re.search(r"[?？]|吗|什么|怎么|为什么|哪里|多少|哪个", _q):
        return "question"
    if str(intent_type) == "元认知报告":
        return "self_review"
    if re.search(r"你好|在吗|谢谢|早安|晚安", _q):
        return "chat"
    return "unknown"


def _m49432_uncertainty_ok(v: Any) -> bool:
    """★493.434：uncertainties 枚举（slot_missing:* 必须带非空槽位名）。"""
    if not isinstance(v, str):
        return False
    if v in UNCERTAINTY_ENUMS:
        return True
    if v.startswith("slot_missing:"):
        _slot = v.split(":", 1)[1]
        return bool(_slot) and len(_slot) <= 20
    return False


def _m49432_validate_v21(frame: dict) -> tuple[bool, str]:
    """★493.434 A164：v2.1 新增字段严格校验（缺失必填/枚举越界/超长/非法 provider 均拒）。"""
    for _k in V21_FIELDS:
        if _k not in frame:
            return False, f"missing:{_k}"
    if frame.get("goal_action") not in GOAL_ACTIONS:
        return False, "goal_action"
    _slots = frame.get("slots")
    if not isinstance(_slots, dict) or set(_slots.keys()) != set(SLOT_KEYS):
        return False, "slots_keys"
    for _sk in SLOT_KEYS:
        _sv = _slots.get(_sk)
        if not isinstance(_sv, str) or len(_sv) > 40:
            return False, f"slots:{_sk}"
    _intent = frame.get("intent")
    if not isinstance(_intent, dict):
        return False, "intent"
    _i_keys = {"qica_raw", "mapped", "route_key_8", "source"}
    if set(_intent.keys()) != _i_keys:
        return False, "intent_keys"
    if not isinstance(_intent.get("qica_raw"), str) or len(_intent.get("qica_raw")) > 80:
        return False, "intent:qica_raw"
    if not isinstance(_intent.get("mapped"), str) or len(_intent.get("mapped")) > 40:
        return False, "intent:mapped"
    if _intent.get("route_key_8") not in ROUTE_KEYS_8:
        return False, "intent:route_key_8"
    if _intent.get("source") not in INTENT_SOURCES:
        return False, "intent:source"
    _exec = frame.get("executor")
    if not isinstance(_exec, dict):
        return False, "executor"
    _e_keys = {"capability_id", "provider", "mode", "read_only"}
    if set(_exec.keys()) != _e_keys:
        return False, "executor_keys"
    if _exec.get("capability_id") not in EXECUTOR_CAPABILITY_IDS:
        return False, "executor:capability_id"
    _prov = _exec.get("provider")
    if (not isinstance(_prov, str) or not _prov.strip() or len(_prov) > 120
            or ".py" in _prov or re.search(r":\d+", _prov)):
        return False, "executor:provider"
    if _exec.get("mode") not in EXECUTOR_MODES:
        return False, "executor:mode"
    if not isinstance(_exec.get("read_only"), bool):
        return False, "executor:read_only"
    _confs = frame.get("confidences")
    if not isinstance(_confs, dict):
        return False, "confidences"
    _c_keys = {"intent_confidence", "evidence_confidence", "execution_confidence"}
    if set(_confs.keys()) != _c_keys:
        return False, "confidences_keys"
    for _ck in ("intent_confidence", "evidence_confidence", "execution_confidence"):
        _cv = _confs.get(_ck)
        if not _num(_cv) or not (0.0 <= float(_cv) <= 1.0):
            return False, f"confidences:{_ck}"
    _unc = frame.get("uncertainties")
    if not isinstance(_unc, list) or len(_unc) > 6:
        return False, "uncertainties"
    if any(not _m49432_uncertainty_ok(_u) for _u in _unc):
        return False, "uncertainties:enum"
    return True, ""


def validate_semantic_frame(frame: Any) -> tuple[bool, str]:
    """Schema 校验（additionalProperties=false + 长度/枚举/格式）；返回 (ok, reason)。

    ★493.434：schema_version==semantic_frame_v2_1 时走 v2.1 新增字段严格校验；
    v2 旧帧仍按原规则通过且不得携带 v2.1 字段（additionalProperties 拦截）。
    """
    if not isinstance(frame, dict):
        return False, "not_dict"
    _sv = frame.get("schema_version")
    _allowed = {"frame_id", "cid", "raw_text", "schema_version", "created_at",
                "speech_act", "goals", "context_refs", "evidence_needs",
                "candidate_capabilities", "needs_clarification",
                "clarification_question", "risk_flags", "compat",
                "would_reject_reason"}
    if _sv == SCHEMA_VERSION_V21:
        _allowed = _allowed | set(V21_FIELDS)
    if any(k not in _allowed for k in frame):
        return False, "additionalProperties"
    for k in ("frame_id", "cid", "raw_text", "schema_version", "created_at",
              "speech_act", "goals", "compat"):
        if k not in frame:
            return False, f"missing:{k}"
    if not isinstance(frame.get("frame_id"), str) or not _FRAME_ID_RE.match(frame["frame_id"]):
        return False, "frame_id"
    if not isinstance(frame.get("cid"), str) or not isinstance(frame.get("raw_text"), str):
        return False, "cid/raw_text"
    if len(frame["raw_text"]) > 500:
        return False, "raw_text_too_long"
    if _sv not in (SCHEMA_VERSION, SCHEMA_VERSION_V21):
        return False, "schema_version"
    if not _num(frame.get("created_at")):
        return False, "created_at"
    if frame.get("speech_act") not in SPEECH_ACTS:
        return False, "speech_act"
    _goals = frame.get("goals")
    if not isinstance(_goals, list) or not (1 <= len(_goals) <= 4):
        return False, "goals_len"
    for _g in _goals:
        if not isinstance(_g, dict):
            return False, "goal_type"
        if not isinstance(_g.get("goal_id"), str) or not _GOAL_ID_RE.match(_g["goal_id"]):
            return False, "goal_id"
        if _g.get("goal_type") not in GOAL_TYPES:
            return False, "goal_type_enum"
        if not isinstance(_g.get("statement"), str) or len(_g["statement"]) > 300:
            return False, "goal_statement"
        if "time_scope" in _g and _g["time_scope"] not in TIME_SCOPES:
            return False, "goal_time_scope"
    if "context_refs" in frame:
        if not isinstance(frame["context_refs"], list):
            return False, "context_refs"
        for _r in frame["context_refs"]:
            if not isinstance(_r, dict) or _r.get("ref_type") not in REF_TYPES:
                return False, "context_ref_type"
            if not isinstance(_r.get("resolved_to"), str) or not _num(_r.get("confidence")) \
                    or not (0.0 <= float(_r["confidence"]) <= 1.0):
                return False, "context_ref_fields"
    if "evidence_needs" in frame:
        if not isinstance(frame["evidence_needs"], list):
            return False, "evidence_needs"
        for _n in frame["evidence_needs"]:
            if not isinstance(_n, dict) or _n.get("evidence_type") not in EVIDENCE_TYPES:
                return False, "evidence_type"
            if not isinstance(_n.get("need_id"), str) or not isinstance(_n.get("goal_id"), str):
                return False, "evidence_fields"
            if len(str(_n.get("query_hint") or "")) > 200:
                return False, "evidence_hint"
    if "candidate_capabilities" in frame:
        if not isinstance(frame["candidate_capabilities"], list):
            return False, "candidate_capabilities"
        for _c in frame["candidate_capabilities"]:
            if not isinstance(_c, dict) or _c.get("capability_id") not in CAPABILITY_IDS:
                return False, "capability_id"
            if not isinstance(_c.get("goal_id"), str):
                return False, "candidate_goal_id"
    if "needs_clarification" in frame and not isinstance(frame["needs_clarification"], bool):
        return False, "needs_clarification"
    if "clarification_question" in frame and (not isinstance(frame["clarification_question"], str)
                                             or len(frame["clarification_question"]) > 200):
        return False, "clarification_question"
    if "risk_flags" in frame:
        if not isinstance(frame["risk_flags"], list) or any(x not in RISK_FLAGS for x in frame["risk_flags"]):
            return False, "risk_flags"
    _compat = frame.get("compat")
    if not isinstance(_compat, dict):
        return False, "compat"
    _c_allowed = {"qica_intent", "route_key_8", "suggested_method", "confidence",
                  "semantic_mapping_version"}
    if any(k not in _c_allowed for k in _compat):
        return False, "compat_additionalProperties"
    for k in ("qica_intent", "route_key_8", "suggested_method", "confidence",
              "semantic_mapping_version"):
        if k not in _compat:
            return False, f"compat_missing:{k}"
    if not isinstance(_compat.get("qica_intent"), str):
        return False, "compat_qica_intent"
    if _compat.get("route_key_8") not in ROUTE_KEYS_8:
        return False, "compat_route_key_8"
    if _compat.get("suggested_method") not in METHODS_9:
        return False, "compat_suggested_method"
    if not _num(_compat.get("confidence")) or not (0.0 <= float(_compat["confidence"]) <= 1.0):
        return False, "compat_confidence"
    if not isinstance(_compat.get("semantic_mapping_version"), str):
        return False, "compat_mapping_version"
    if "would_reject_reason" in frame and (not isinstance(frame["would_reject_reason"], str)
                                           or len(frame["would_reject_reason"]) > 120):
        return False, "would_reject_reason"
    if _sv == SCHEMA_VERSION_V21:
        return _m49432_validate_v21(frame)
    return True, ""


def build_semantic_frame(*args, **kwargs) -> dict | None:
    """纯函数构建 SemanticFrame v2（无 LLM/网络/IO；解析失败/缺原文返回 None）。"""
    raw_text = kwargs.pop("raw_text", kwargs.pop("text", kwargs.pop("content", None)))
    classification = kwargs.pop("classification", kwargs.pop("classification_result",
                                                           kwargs.pop("qica_result", None)))
    if raw_text is None and args:
        raw_text = args[0]
    if classification is None and len(args) > 1 and isinstance(args[1], dict):
        classification = args[1]
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None
    if not isinstance(classification, dict):
        classification = {}
    cid = kwargs.pop("cid", kwargs.pop("correlation_id",
                                       classification.get("correlation_id", "")))
    cid = "" if cid is None else str(cid)
    now = kwargs.pop("now", kwargs.pop("created_at", None))
    _now = float(now) if _num(now) else time.time()
    # ★493.434 A164 v2.1：可选新参数；全缺省 → 不写 v2.1 字段（旧 v2 帧逐字不变）
    _v21_sv = kwargs.pop("schema_version", None)
    _v21_ga = kwargs.pop("goal_action", None)
    _v21_slots = kwargs.pop("slots", None)
    _v21_intent = kwargs.pop("intent", None)
    _v21_executor = kwargs.pop("executor", None)
    _v21_conf = kwargs.pop("confidences", None)
    _v21_unc = kwargs.pop("uncertainties", None)
    _v21_on = (_v21_sv == SCHEMA_VERSION_V21) or any(
        _x is not None for _x in (_v21_ga, _v21_slots, _v21_intent, _v21_executor,
                                  _v21_conf, _v21_unc))
    _raw = raw_text[:500]
    intent_type = str(classification.get("intent_type") or classification.get("qica_intent_raw") or "一般对话")
    method_in = classification.get("suggested_method")
    if method_in is None:
        method_in = kwargs.get("suggested_method", "knowledge_retrieve")
    method_in = str(method_in or "")
    paths_in = classification.get("knowledge_paths", classification.get("paths", kwargs.get("knowledge_paths")))
    if paths_in is None:
        paths_in = ["/知识"]
    conf_in = classification.get("confidence", classification.get("intent_confidence",
                                                                  kwargs.get("confidence", 0.0)))
    try:
        _conf = float(conf_in)
        if not (_num(_conf) and 0.0 <= _conf <= 1.0):
            _conf = 0.0
    except (TypeError, ValueError) as _ecf:
        _LOG.debug("semantic_frame_v2 confidence fallback: %s", type(_ecf).__name__)
        _conf = 0.0
    if isinstance(conf_in, float) and (math.isnan(conf_in) or math.isinf(conf_in)):
        _conf = 0.0
    route_key = classification.get("route_key_8") or _INTENT_TO_ROUTE.get(intent_type, "知识")
    mapping_ver = str(classification.get("semantic_mapping_version") or "v1_20261219")
    speech_act = kwargs.get("speech_act") or _speech_act(raw_text, intent_type)
    # goals 多目标拆分（至少 1 个，最多 4 个）
    _clauses = _split_goals(raw_text)
    if not _clauses:
        _clauses = [raw_text.strip()[:300]]
    goals = []
    for _i, _cl in enumerate(_clauses[:4], 1):
        _gt = _classify_goal(_cl)
        goals.append({
            "goal_id": f"g{_i}",
            "goal_type": _gt,
            "statement": _cl[:300],
        })
    # context refs：调用方传入摘要/视图（不自己读盘）
    context_refs = []
    _in_refs = kwargs.get("context_refs")
    _view = kwargs.get("dialogue_state_view")
    if isinstance(_in_refs, list):
        for _r in _in_refs[:3]:
            if isinstance(_r, dict) and _r.get("ref_type") in REF_TYPES:
                context_refs.append({
                    "ref_type": _r.get("ref_type"),
                    "resolved_to": _clip(_r.get("resolved_to"), 80),
                    "confidence": (float(_r.get("confidence"))
                                   if _num(_r.get("confidence")) and 0 <= float(_r.get("confidence")) <= 1 else 0.5),
                })
    elif isinstance(_view, dict) and isinstance(_view.get("last_turn"), dict) and _view["last_turn"]:
        context_refs.append({"ref_type": "previous_answer", "resolved_to": "last_turn.answer_preview", "confidence": 0.8})
        if _view["last_turn"].get("finished") is True:
            context_refs.append({"ref_type": "current_task", "resolved_to": "last_turn.finished", "confidence": 0.8})
    # evidence needs 固定映射
    evidence_needs = []
    _nid = 0
    for _g in goals:
        for _et in _EVIDENCE_MAP.get(_g["goal_type"], ("local_knowledge",)):
            _nid += 1
            evidence_needs.append({
                "need_id": f"n{_nid}", "goal_id": _g["goal_id"],
                "evidence_type": _et, "query_hint": _g["statement"][:200],
                "required": True,
            })
    # candidate capabilities（不执行）
    candidate_caps = []
    for _g in goals:
        for _cap in _CAP_MAP.get(_g["goal_type"], ("local_knowledge_retrieve",)):
            candidate_caps.append({"capability_id": _cap, "goal_id": _g["goal_id"],
                                   "reason": f"goal_type={_g['goal_type']}", "read_only": True})
    # 字段级白名单校验（非法只记 would_reject_reason，不改 compat 原值）
    _reject = ""
    if method_in not in METHODS_9:
        _reject = "method_not_in_enum"
    # ★493.405：用原始 paths_in 判类型/条数/长度（截断前！），共享单一真源 valid_path；超长先拒
    if not _reject and (
            not isinstance(paths_in, (list, tuple))
            or len(paths_in) > MAX_PATHS
            or any((not isinstance(x, str)) or len(x) > MAX_PATH_LEN or not _valid_path(x)
                   for x in paths_in)):
        _reject = "paths_not_whitelisted"
    compat = {
        "qica_intent": intent_type[:80],
        "route_key_8": route_key if route_key in ROUTE_KEYS_8 else "知识",
        "suggested_method": method_in[:80],
        "confidence": _conf,
        "semantic_mapping_version": mapping_ver[:40],
    }
    # risk flags
    risks = []
    if speech_act == "followup" and not context_refs:
        risks.append("followup_without_antecedent")
    if re.search(r"不是|没有|不要|别|未|否", raw_text):
        risks.append("negation_may_false_positive")
    if "我" in raw_text and re.search(r"刚才|最近|上一轮|昨天", raw_text):
        risks.append("relative_time_may_hit_wrong_window")
    if len(goals) > 1:
        risks.append("multi_goal_may_trouble_dispatch")
    # ★493.446 A164 G1：低 margin 澄清帧标记（开关默认关；关时 needs_clarification 恒 False）
    _low_margin = bool(classification.get("low_margin"))
    _second_intent = str(classification.get("second_intent") or "")
    _clar_on = False
    try:
        import config as _c446
        _clar_on = bool(getattr(_c446, "ENABLE_M49446_LOW_MARGIN_CLARIFY", False))
    except Exception as _e446c:
        silent_exc(_e446c, where="semantic_frame_v2.build_semantic_frame.clarify_cfg",
                   level="debug")
        _clar_on = False
    _needs_clar = bool(_clar_on and _low_margin)
    frame = {
        "schema_version": SCHEMA_VERSION,
        "frame_id": _frame_id(cid, raw_text, _now),
        "cid": cid,
        "raw_text": _raw,
        "created_at": float(_now),
        "speech_act": speech_act,
        "goals": goals,
        "context_refs": context_refs,
        "evidence_needs": evidence_needs,
        "candidate_capabilities": candidate_caps,
        "needs_clarification": _needs_clar,
        "risk_flags": risks,
        "compat": compat,
    }
    if _needs_clar:
        if _second_intent and _second_intent != intent_type:
            _clar_q = f"我不太确定你的意思，你是想问「{intent_type}」还是「{_second_intent}」？"
        else:
            _clar_q = f"我不太确定你的意思，你是想「{intent_type}」吗？"
        frame["clarification_question"] = _clar_q[:200]
    if _v21_on:
        frame["schema_version"] = SCHEMA_VERSION_V21
        _ga_out = _v21_ga if _v21_ga is not None else "none"
        _slots_in = _v21_slots if isinstance(_v21_slots, dict) else {}
        frame["goal_action"] = _ga_out
        frame["slots"] = {
            _sk: ("" if _slots_in.get(_sk) is None else str(_slots_in.get(_sk))[:40])
            for _sk in SLOT_KEYS
        }
        _int_in = _v21_intent if isinstance(_v21_intent, dict) else {}
        _route_out = compat["route_key_8"]
        frame["intent"] = {
            "qica_raw": str(_int_in.get("qica_raw", intent_type))[:80],
            "mapped": str(_int_in.get("mapped", _route_out))[:40],
            "route_key_8": _int_in.get("route_key_8", _route_out),
            "source": _int_in.get("source", "local"),
        }
        _exec_in = _v21_executor if isinstance(_v21_executor, dict) else {}
        _cap_def = _ga_out if _ga_out in EXECUTOR_CAPABILITY_IDS else "multi_step"
        frame["executor"] = {
            "capability_id": _exec_in.get("capability_id", _cap_def),
            "provider": _exec_in.get("provider", "multi_step:plan"),
            "mode": _exec_in.get("mode", "read"),
            "read_only": _exec_in.get("read_only", True),
        }
        _conf_in = _v21_conf if isinstance(_v21_conf, dict) else {}
        frame["confidences"] = {
            "intent_confidence": _conf_in.get("intent_confidence", _conf),
            "evidence_confidence": _conf_in.get("evidence_confidence", 0.0),
            "execution_confidence": _conf_in.get("execution_confidence", 0.0),
        }
        frame["uncertainties"] = (
            list(_v21_unc) if isinstance(_v21_unc, (list, tuple)) else [])
    if _reject:
        frame["would_reject_reason"] = _reject
    return frame


def semantic_frame_digest(frame: dict, max_len: int = 200) -> str:
    """SemanticFrame 摘要（紧凑 JSON 截断 ≤max_len；不含用户问题全文）。"""
    if not isinstance(frame, dict):
        return ""
    _summary = {
        "frame_id": _clip(frame.get("frame_id"), 30),
        "speech_act": _clip(frame.get("speech_act"), 20),
        "goals": [{"goal_id": _clip(g.get("goal_id"), 4),
                   "goal_type": _clip(g.get("goal_type"), 24)}
                  for g in (frame.get("goals") or [])[:4] if isinstance(g, dict)],
        "route_key_8": _clip((frame.get("compat") or {}).get("route_key_8"), 8),
        "method": _clip((frame.get("compat") or {}).get("suggested_method"), 32),
        "reject": _clip(frame.get("would_reject_reason"), 32),
    }
    _txt = json.dumps(_summary, ensure_ascii=False, separators=(",", ":"))
    return _txt[:max(1, int(max_len))]
