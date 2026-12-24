# -*- coding: utf-8 -*-
"""★493.435 A164 S1/S2：表达层四元组只读装配 + 诚实判定 + 检索证据生产。

纯函数模块：无 IO/无网络/无 LLM/不落盘；开关默认关时不参与任何行为。
- 四元组：X（判断要做什么）/ Y（查到什么）/ Z（不确定什么，枚举）/ W（建议下一步）。
- 硬规则：R1 无依据不填段、R2 Z 枚举、R3 W 可执行/固定不会、R4 只诚实时态、R5 长度/禁用分析腔词。
- `_m49433_would_rewrite` 只计算“若开闸会不会改写”，结果仅由调用方写 trace。
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.capability_plan import CAPABILITY_IDS as _CAP_IDS

_LOG = logging.getLogger("pulse.honest_quad")
HONEST_QUAD_MAX_SEG = 120
HONEST_QUAD_MAX_TOTAL = 400
HONEST_QUAD_MAX_ITEMS = 5
HONEST_QUAD_MAX_EVIDENCE_LEN = 160
NO_CAPABILITY_TEXT = "我现在没有能执行这个的模块"
GAP_ENUMS = (
    "intent_ambiguous", "evidence_missing", "evidence_stale",
    "cannot_execute", "scope_unclear",
)
HONEST_GAP_ENUMS = GAP_ENUMS
ANALYSIS_MARKERS = ("首先", "其次", "综上", "总体来看", "值得注意的是", "综上所述")
WHITELIST_METHODS = frozenset({
    "direct_answer", "time", "identity", "status", "relationship", "math",
    "code_reasoning", "self_report", "meta_dialog",
})
_WHITELIST_PREFIXES = ("direct", "time", "math", "identity", "self_report",
                       "code_reasoning")
_HONEST_DENIAL_MARKERS = (
    "我没查到", "没有查到", "查不到", "暂时没有找到", "不确定", "不能编",
    "没有相关", "无法确认", "我不会", "没有找到相关", "没查到", "抱歉，刚才",
)
_PURE_TIME_RE = re.compile(
    r"(?:今天|今日|现在|目前|今年|当前).{0,4}(?:几号|几日|几点|几时|星期几|周几|几月|哪年|哪一年|什么时间)|"
    r"^(?:今天|今日|现在|目前|今年)\s*(?:几号|几日|几点|几时|星期几|周几|几月|哪一年|哪年|什么时间)?[?？]?$")
_KNOWLEDGE_METHODS = frozenset({
    "knowledge", "qica_knowledge", "knowledge_match", "knowledge_retrieve",
    "qica_knowledge_retrieve", "local_knowledge_retrieve",
})
KNOWLEDGE_METHODS = _KNOWLEDGE_METHODS
_CAP_ALLOWED = set(_CAP_IDS) | {"multi_step"}


class QuadDict(dict):
    """四元组字段容器：缺省段按空串读取（同时支持 `'Y' in q` 为 False）。"""

    def __missing__(self, key):
        return ""

    def get(self, key, default=None):
        if key in self:
            return self[key]
        return "" if default is None else default


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def _sanitize_style(text: Any, limit: int = HONEST_QUAD_MAX_SEG) -> str:
    _s = "" if text is None else str(text)
    for _w in ("总体来看", "值得注意的是", "综上所述", "首先", "其次", "综上"):
        _s = _s.replace(_w, "")
    _s = _s.strip()
    return _s[:limit]


def _as_evidence_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        _v = value.strip()
        return [_v] if _v else []
    if isinstance(value, dict):
        for _k in ("evidence_list", "evidence", "items", "evidence_ids"):
            if isinstance(value.get(_k), (list, tuple)):
                return [str(x).strip() for x in value.get(_k) if str(x).strip()]
        _one = value.get("id") or value.get("summary") or value.get("content")
        return [str(_one).strip()] if _one and str(_one).strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if x is not None and str(x).strip()]
    return []


def _extract_capability(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        _v = value.strip()
        return _v if _v in _CAP_ALLOWED else ""
    if isinstance(value, dict):
        for _k in ("capability_id", "cap_id", "action_id", "capability"):
            _c = _extract_capability(value.get(_k))
            if _c:
                return _c
        for _k in ("capability_ids", "capabilities"):
            _c = _extract_capability(value.get(_k))
            if _c:
                return _c
        return ""
    if isinstance(value, (list, tuple)):
        for _x in value:
            _c = _extract_capability(_x)
            if _c:
                return _c
    return ""


def normalize_gap(gap: Any, *, warn: bool = True) -> str:
    """★493.435 R2：Z 缺口枚举归一；非法值回落 scope_unclear 并记 WARNING。"""
    if isinstance(gap, (list, tuple)):
        for _g in gap:
            if isinstance(_g, str) and _g in GAP_ENUMS:
                return _g
        if gap == [] or gap == ():
            return "scope_unclear"
    if isinstance(gap, str) and gap in GAP_ENUMS:
        return gap
    if warn:
        _LOG.warning("[M49433] 四元组 Z 段缺口枚举非法: %r → 回落 scope_unclear", gap)
    return "scope_unclear"


# 兼容别名
_m49433_normalize_gap = normalize_gap


def build_honest_quad(
    intent_type: Any = "",
    confidence: Any = 0.0,
    evidence_list: Any = None,
    capability_hit: Any = None,
    gap: Any = None,
    *,
    intent_confidence: Any = None,
    evidence: Any = None,
    capability: Any = None,
    capability_id: Any = None,
    capability_ids: Any = None,
    gap_enum: Any = None,
    uncertainties: Any = None,
    goal_action: Any = None,
    intent: Any = None,
    source_id: Any = "",
    **kwargs: Any,
) -> QuadDict:
    """装配四元组字段 X/Y/Z/W（R1-R5；无依据段省略，Y 缺证据时不写键）。"""
    _intent = "" if intent_type is None else str(intent_type).strip()
    if not _intent and intent is not None:
        _intent = str(intent).strip()
    _conf_raw = intent_confidence if intent_confidence is not None else confidence
    try:
        _conf = float(_conf_raw)
        if not (_conf == _conf):
            _conf = 0.0
    except (TypeError, ValueError) as _e433c:
        silent_exc(_e433c, where="honest_quad.build_honest_quad.conf", level="debug")
        _conf = 0.0
    _conf = max(0.0, min(1.0, _conf))
    _ev = _as_evidence_list(evidence_list if evidence_list is not None else evidence)
    if not _ev and "evidence_items" in kwargs:
        _ev = _as_evidence_list(kwargs.get("evidence_items"))
    _cap = _extract_capability(
        capability_hit if capability_hit is not None else
        (capability if capability is not None else
         (capability_id if capability_id is not None else capability_ids)))
    _gap_in = gap if gap is not None else (gap_enum if gap_enum is not None else uncertainties)
    _explicit_gap = _gap_in is not None
    _gap = normalize_gap(_gap_in if _explicit_gap else None, warn=_explicit_gap)
    if not _explicit_gap:
        if not _intent:
            _gap = "intent_ambiguous"
        elif not _ev:
            _gap = "evidence_missing"
        elif not _cap:
            _gap = "cannot_execute"
        else:
            _gap = "scope_unclear"
    _action = str(goal_action or "").strip()
    out = QuadDict()
    if _intent:
        _x_act = _action or _intent
        out["X"] = _sanitize_style(
            f"我判断你要做的是：{_x_act}（意图={_intent} 置信={_conf:.2f}）",
            HONEST_QUAD_MAX_SEG)
    # Y：无证据不填段（键省略；QuadDict 缺省返回 ""）
    if _ev:
        _src = str(source_id or "").strip()
        if not _src:
            _first = _ev[0]
            if "|" in _first:
                _parts = _first.split("|")
                _src = _parts[1] if len(_parts) > 1 else ""
            _src = _src or "local_evidence"
        _ev_txt = "；".join(_ev[:3])
        out["Y"] = _sanitize_style(
            f"我查到的是：{_ev_txt}（来源={_src[:40]}）", HONEST_QUAD_MAX_SEG)
    out["Z"] = _sanitize_style(
        f"我不确定的是：{_gap}", HONEST_QUAD_MAX_SEG)
    if _cap:
        out["W"] = _sanitize_style(f"我建议下一步：{_cap}", HONEST_QUAD_MAX_SEG)
    else:
        out["W"] = _sanitize_style(f"我建议下一步：{NO_CAPABILITY_TEXT}",
                                   HONEST_QUAD_MAX_SEG)
    # R5：每段≤120，总≤400（从最长段开始收敛，保留 Z/W 固定语义）
    _keys = [k for k in ("X", "Y", "Z", "W") if k in out]
    for _k in _keys:
        out[_k] = out[_k][:HONEST_QUAD_MAX_SEG]
    while True:
        _total = sum(len(out[_k]) for _k in _keys) + max(0, len(_keys) - 1)
        if _total <= HONEST_QUAD_MAX_TOTAL:
            break
        _longest = max(_keys, key=lambda k: len(out[k]))
        _excess = _total - HONEST_QUAD_MAX_TOTAL
        _new_len = max(1, len(out[_longest]) - _excess)
        if _new_len >= len(out[_longest]):
            break
        out[_longest] = out[_longest][:_new_len]
    return out


# 兼容别名（不同调用方/探测名）
assemble_honest_quad = build_honest_quad
build_quad = build_honest_quad
m49433_build_quad = build_honest_quad


def render_honest_quad(quad: Any = None, **kwargs: Any) -> str:
    """把四元组字段渲染为文本（缺 Y 则不输出 Y 行；总长≤400）。"""
    _q = quad if isinstance(quad, dict) else build_honest_quad(**kwargs)
    _lines = [str(_q.get(k) or "") for k in ("X", "Y", "Z", "W")]
    _out = "\n".join(x for x in _lines if x)
    return _out[:HONEST_QUAD_MAX_TOTAL]


render_quad = render_honest_quad


def is_analysis_style(answer: Any) -> bool:
    _a = "" if answer is None else str(answer)
    return any(_w in _a for _w in ANALYSIS_MARKERS)


def is_honest_denial(answer: Any) -> bool:
    _a = "" if answer is None else str(answer)
    return any(_w in _a for _w in _HONEST_DENIAL_MARKERS)


def is_pure_time_question(question: Any) -> bool:
    _q = "" if question is None else str(question).strip()
    if not _q:
        return False
    if _q in ("今天几号", "现在几点", "今年是哪年", "今年是哪一年"):
        return True
    _q2 = re.sub(r"^(?:曈曈|你|我)\s*", "", _q)
    return bool(_PURE_TIME_RE.search(_q2))


def _m49433_would_rewrite(
    answer: Any = "",
    evidence_list: Any = None,
    method: Any = "",
    *args: Any,
    **kwargs: Any,
) -> tuple[bool, str]:
    """S1 只读判定：返回 (若开闸会不会改写, 原因)；不修改文本/不落盘。"""
    if isinstance(answer, dict):
        _d = answer
        answer = _d.get("answer", _d.get("text", ""))
        if evidence_list is None:
            evidence_list = (_d.get("evidence_list") or _d.get("evidence") or
                             _d.get("final_answer_evidence_list"))
        if not method:
            method = _d.get("method", "")
        for _k in ("question", "intent_type", "confidence"):
            if _k not in kwargs and _k in _d:
                kwargs[_k] = _d[_k]
    elif answer is None:
        answer = kwargs.get("answer", kwargs.get("text", kwargs.get("reply", "")))
    if evidence_list is None:
        evidence_list = kwargs.get("evidence", kwargs.get("evidence_items"))
    _ev = _as_evidence_list(evidence_list)
    if _ev:
        return False, "evidence_present"
    _m = "" if method is None else str(method)
    _q = str(kwargs.get("question") or kwargs.get("raw_text") or "")
    _ans = "" if answer is None else str(answer)
    _src = str(kwargs.get("final_answer_source") or kwargs.get("source") or "local")
    if _src not in ("", "local"):
        return False, "non_local_source"
    if _m in WHITELIST_METHODS or any(_m.startswith(_p) for _p in _WHITELIST_PREFIXES):
        return False, "whitelist_method"
    if is_pure_time_question(_q) or (
            is_pure_time_question(_ans) or
            ("现在是" in _ans and any(x in _ans for x in ("年", "月", "星期", "日")))):
        return False, "whitelist_time"
    if is_honest_denial(_ans):
        return False, "already_honest"
    if is_analysis_style(_ans):
        return True, "evidence_missing"
    return False, "no_analysis_style"


# 兼容别名
would_rewrite = _m49433_would_rewrite
m49433_would_rewrite = _m49433_would_rewrite
_m49433_should_rewrite = _m49433_would_rewrite


def _evidence_line(node: Any, method: str, default_path: str) -> str:
    if isinstance(node, dict):
        _get = node.get
    else:
        _get = lambda k, d=None: getattr(node, k, d)  # noqa: E731
    _id = _get("id") or _get("node_id") or ""
    _src = _get("source") or _get("source_organ") or method or "local_knowledge_retrieve"
    _path = _get("path") or _get("space_path") or default_path
    _ts = _get("timestamp")
    if _ts is None:
        _ts = _get("ts")
    if _ts is None:
        _ts = _get("created_at")
    if _ts is None:
        _ts = "-"
    _id = "-" if _id in (None, "") else str(_id)
    _src = "-" if _src in (None, "") else str(_src)
    _path = "-" if _path in (None, "") else str(_path)
    _ts = "-" if _ts in (None, "") else str(_ts)
    return f"{_id}|{_src}|{_path}|{_ts}"


def build_knowledge_evidence_list(
    question: Any = "",
    answer: Any = "",
    method: Any = "",
    nodes: Any = None,
    now: Any = None,
    *,
    limit: int = HONEST_QUAD_MAX_ITEMS,
    max_len: int = HONEST_QUAD_MAX_EVIDENCE_LEN,
    **kwargs: Any,
) -> list[str]:
    """★493.435 S2：检索路径证据生产（`id|source|path|ts`，≤5 条，每条≤160 字）。"""
    _q = "" if question is None else str(question)
    _a = "" if answer is None else str(answer)
    _m = "" if method is None else str(method)
    _nodes = nodes if isinstance(nodes, (list, tuple)) else ([] if nodes is None else [nodes])
    _out: list[str] = []
    _seen: set[str] = set()
    for _n in _nodes:
        if len(_out) >= max(1, min(HONEST_QUAD_MAX_ITEMS, int(limit or 5))):
            break
        _line = _evidence_line(_n, _m, "/知识")
        _line = _line[:max(1, min(HONEST_QUAD_MAX_EVIDENCE_LEN, int(max_len or 160)))]
        if _line and _line not in _seen:
            _seen.add(_line)
            _out.append(_line)
    if not _out and (_a.strip() or _q.strip()):
        _ts = now if now is not None else time.time()
        try:
            _id = "knowledge:" + hashlib.sha1(
                f"{_q}|{_a}".encode("utf-8", errors="replace")).hexdigest()[:12]
            _line = f"{_id}|{_m or 'local_knowledge_retrieve'}|/知识|{_ts}"
            _out.append(_line[:max(1, min(HONEST_QUAD_MAX_EVIDENCE_LEN, int(max_len or 160)))])
        except Exception as _e:
            silent_exc(_e, where="honest_quad.build_knowledge_evidence_list",
                       level="debug")
    return _out[:max(1, min(HONEST_QUAD_MAX_ITEMS, int(limit or 5)))]


# 兼容别名
m49433_knowledge_evidence_list = build_knowledge_evidence_list
