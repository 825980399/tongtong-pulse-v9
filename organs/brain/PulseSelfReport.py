# -*- coding: utf-8 -*-
"""★493.408 WP-C2：PulseSelfReport 只读自审报告器（纯本地只读，无模型/网络/盘写）。

- 证据数据结构：LearningEvidence / SelfDefectItem（键固定）；
- Provider：legs_learn_provider / code_learning_provider / self_awareness_provider；
- 答案整理：build_self_report_answer / extract_code_evidence / build_code_reasoning_answer。
本模块不读写生产 data/（调用方注入路径或夹具；生产 handler 只读既有数据源）。
"""
from __future__ import annotations

import logging
import math
import os
import re
import time
from dataclasses import dataclass
from typing import Any

_LOG = logging.getLogger(__name__)

ISSUE_TYPES = (
    "hardcoded_template",
    "overwrite_main_chain",
    "missing_handler",
    "low_priority_detector",
    "trace_distortion",
    "other",
)
SEVERITIES = ("P0", "P1", "P2")
_BANNED_TEMPLATE_WORDS = ("递进式深度思考", "广度思考", "前提追问", "三轮递进")
_HONEST_CODE_REASONING = "该问题缺少代码上下文，我无法做代码类推理。"


@dataclass
class LearningEvidence:
    source: str
    path: str
    payload: Any
    timestamp: Any
    summary: str

    def __post_init__(self) -> None:
        self.source = str(self.source or "")
        self.path = str(self.path or "")
        self.summary = str(self.summary or "")[:100]

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "path": self.path,
            "payload": self.payload,
            "timestamp": self.timestamp,
            "summary": self.summary[:100],
        }


@dataclass
class SelfDefectItem:
    location: str
    issue_type: str
    severity: str
    description: str

    def __post_init__(self) -> None:
        self.location = str(self.location or "")
        self.issue_type = (str(self.issue_type or "other")
                           if str(self.issue_type or "") in ISSUE_TYPES else "other")
        self.severity = (str(self.severity or "P2")
                         if str(self.severity or "") in SEVERITIES else "P2")
        self.description = str(self.description or "")[:200]

    def to_dict(self) -> dict:
        return {
            "location": self.location,
            "issue_type": self.issue_type,
            "severity": self.severity,
            "description": self.description[:200],
        }


def _scrub_banned(text: str) -> str:
    _out = str(text or "")
    for _w in _BANNED_TEMPLATE_WORDS:
        _out = _out.replace(_w, "")
    return _out


def _safe_int(value: Any, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as _e:
        _LOG.debug("PulseSelfReport safe_int invalid: %s", type(_e).__name__)
        return default


def _default_legs_learn_log_path() -> str:
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "data", "stream", "legs_learn_log.json")


def legs_learn_provider(days: int = 30, limit: int = 20,
                        learn_log_path: str | None = None) -> list[dict]:
    """只读查询双腿学习日志并转证据项（缺数据/异常→[]，不写盘）。"""
    try:
        from organs.motor.PulseLegs import PulseLegs
        if limit is None or isinstance(limit, bool):
            _lim = 20
        else:
            _lim = min(50, _safe_int(limit, 20))
        _rows = PulseLegs.query_recent_learn_log(days=days, limit=_lim,
                                                 path=learn_log_path)
    except Exception as _e:
        _LOG.debug("legs_learn_provider failed: %s", type(_e).__name__)
        return []
    if not isinstance(_rows, list):
        return []
    _path_str = str(learn_log_path) if learn_log_path else _default_legs_learn_log_path()
    _out: list[dict] = []
    for _i, _row in enumerate(_rows):
        if not isinstance(_row, dict):
            continue
        _ts = _row.get("timestamp")
        _summary = str(_row.get("content_preview") or "")[:100]
        _out.append({
            "id": f"legs:{_ts}:{_i}",
            "source": "legs_learn_log",
            "path": _path_str,
            "payload": dict(_row),
            "timestamp": _ts,
            "summary": _summary,
        })
    return _out


def _node_field(node: Any, key: str) -> Any:
    if isinstance(node, dict):
        return node.get(key)
    return getattr(node, key, None)


def _ts_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        _f = float(value)
    except (TypeError, ValueError, OverflowError) as _e:
        _LOG.debug("code_learning_provider timestamp invalid: %s", type(_e).__name__)
        return None
    if not math.isfinite(_f):
        return None
    return _f


def code_learning_provider(node_pool: Any, limit: int = 20) -> list[dict]:
    """只读查询 /自我理解/代码 的 L2/L3 节点并转证据项（异常各自吞掉记 debug）。"""
    if node_pool is None:
        return []
    try:
        _query = getattr(node_pool, "query", None)
    except Exception as _e:
        _LOG.debug("code_learning_provider getattr query: %s", type(_e).__name__)
        return []
    if not callable(_query):
        return []
    _lim = max(1, _safe_int(limit, 20))
    _raw: list[dict] = []
    for _lv in ("L2", "L3"):
        try:
            _nodes = _query(evol_level=_lv, space_path_prefix="/自我理解/代码",
                            limit=_lim)
        except Exception as _e:
            _LOG.debug("code_learning_provider query %s failed: %s",
                       _lv, type(_e).__name__)
            continue
        if not isinstance(_nodes, list):
            continue
        for _node in _nodes:
            _nid = _node_field(_node, "node_id")
            _sp = _node_field(_node, "space_path")
            _val = _node_field(_node, "value")
            _ts = _node_field(_node, "timestamp")
            _nid_s = "" if _nid is None else str(_nid)
            _sp_s = "" if _sp is None else str(_sp)
            _val_s = "" if _val is None else str(_val)
            _path = _sp_s or _nid_s
            _raw.append({
                "source": "code_learning_stats",
                "path": _path,
                "payload": {
                    "node_id": _nid,
                    "space_path": _sp_s,
                    "value": _val_s[:500],
                    "timestamp": _ts,
                },
                "timestamp": _ts,
                "summary": _val_s[:100],
                "_sort_ts": _ts_float(_ts),
                "_dedup": _nid_s or f"{_path}|{_val_s}",
            })
    _raw.sort(key=lambda r: (
        r.get("_sort_ts") is not None,
        r.get("_sort_ts") if r.get("_sort_ts") is not None else 0.0,
    ), reverse=True)
    _seen: set = set()
    _out: list[dict] = []
    for _r in _raw:
        _key = _r.pop("_dedup", "")
        _r.pop("_sort_ts", None)
        if _key in _seen:
            continue
        _seen.add(_key)
        _out.append(_r)
    return _out


def _map_issue_type(issue_type: Any, description: Any) -> str:
    _t = str(issue_type or "").strip()
    if _t in ISSUE_TYPES:
        return _t
    _hay = f"{_t} {str(description or '')}".lower()
    _rules = (
        ("trace_distortion", ("trace", "轨迹", "失真", "distort", "篡改")),
        ("overwrite_main_chain", ("overwrite", "main_chain", "main chain",
                                  "覆盖主链", "覆盖", "抢占", "抢先", "旁路")),
        ("hardcoded_template", ("hardcoded", "hard_code", "硬编码", "模板",
                                "template", "固定词", "固定话术")),
        ("missing_handler", ("missing_handler", "missing handler", "missing",
                             "缺处理", "缺少处理", "未处理", "handler 缺失",
                             "handler缺失", "无 handler")),
        ("low_priority_detector", ("low_priority", "low priority", "低优先级",
                                   "优先级", "detector", "检测器")),
    )
    for _name, _words in _rules:
        if any(_w in _hay for _w in _words):
            return _name
    return "other"


def _severity_to_level(severity: Any) -> str:
    _s = str(severity or "").strip().lower()
    if _s == "high":
        return "P0"
    if _s == "medium":
        return "P1"
    return "P2"


def _provider_severity(raw: Any) -> str | None:
    """★493.408补正 B1：provider 侧二次 severity 过滤与 P 级映射。

    SelfInspector.detect_code_issues(target_organs=...) 定向扫描会早退跳过
    min_severity 过滤（既有旁债，本批不改扫描器），故这里返回后兜底：
    high→P0；medium/缺失/空/未知→P1（与扫描器文档口径一致）；low/info→None(跳过)。
    注：`_severity_to_level` 的 P2 映射保留给未来/其他显式传入场景，本路径不再产生 P2。
    """
    _sev = str(raw or "").strip().lower()
    if _sev in ("low", "info"):
        return None
    if _sev == "high":
        return "P0"
    if _sev == "medium":
        return "P1"
    return "P1"


def self_awareness_provider(
        inspector: Any,
        target_organs: tuple[str, ...] = ("PulseInnerWorld", "PulseCortex",
                                          "PulseSemanticComprehension"),
        limit: int = 10) -> list[dict]:
    """只读调用 SelfInspector.detect_code_issues（medium+）并映射为缺陷证据。

    ★493.408补正 B1：调 detect_code_issues 后先逐条按 severity 二次过滤
    （仅保留 high/medium/缺失/未知→P0/P1；low/info 直接跳过），再取前 limit 条，
    避免定向扫描旁债返回的 low/info 冒充 medium+ 或挤掉真正的 high/medium。
    """
    if inspector is None:
        return []
    try:
        _detect = getattr(inspector, "detect_code_issues", None)
    except Exception as _e:
        _LOG.debug("self_awareness_provider getattr: %s", type(_e).__name__)
        return []
    if not callable(_detect):
        return []
    try:
        _issues = _detect(target_organs=list(target_organs), min_severity="medium")
    except Exception as _e:
        _LOG.debug("self_awareness_provider detect failed: %s", type(_e).__name__)
        return []
    if not isinstance(_issues, list):
        return []
    _lim = max(0, _safe_int(limit, 10))
    _out: list[dict] = []
    for _it in _issues:
        if len(_out) >= _lim:
            break
        if not isinstance(_it, dict):
            continue
        _severity = _provider_severity(_it.get("severity"))
        if _severity is None:
            continue
        _file = _it.get("file") or _it.get("file_path") or _it.get("path") or ""
        _file_s = str(_file or "").strip()
        _line_raw = _it.get("line")
        _line_n = 0
        if _line_raw is not None and not isinstance(_line_raw, bool):
            try:
                _line_n = int(_line_raw)
            except (TypeError, ValueError, OverflowError) as _e:
                _LOG.debug("self_awareness_provider line invalid: %s",
                           type(_e).__name__)
                _line_n = 0
        _loc = f"{_file_s}:{_line_n}" if _line_n > 0 else (_file_s or "unknown")
        _desc = str(_it.get("description") or "")[:200]
        _itype = _map_issue_type(_it.get("type"), _desc)
        _item = SelfDefectItem(location=_loc, issue_type=_itype,
                               severity=_severity, description=_desc)
        _payload = {
            "issue_type": _item.issue_type,
            "severity": _item.severity,
            "description": _item.description[:200],
        }
        _out.append({
            "id": f"self_awareness:{_item.location}:{_item.issue_type}",
            "source": "self_awareness",
            "path": _item.location,
            "payload": _payload,
            "timestamp": None,
            "summary": _item.description[:100],
        })
    return _out


def _collect_step_evidence(steps: Any, capability_id: str,
                           source: str) -> list[dict]:
    _out: list[dict] = []
    if not isinstance(steps, list):
        return _out
    for _st in steps:
        if not isinstance(_st, dict):
            continue
        _ev = _st.get("evidence")
        if not isinstance(_ev, list):
            continue
        _cap = str(_st.get("capability_id") or "")
        for _item in _ev:
            if not isinstance(_item, dict):
                continue
            if _cap == capability_id or str(_item.get("source") or "") == source:
                _out.append(_item)
    return _out


def build_self_report_answer(question: str, plan_result: dict, *,
                             days: int = 30) -> str:
    """只基于 plan_result["steps"] 真实证据拼装自审报告（不自造数字/锚点）。"""
    _days = _safe_int(days, 30)
    _plan = plan_result if isinstance(plan_result, dict) else {}
    _steps = _plan.get("steps")
    _legs = _collect_step_evidence(_steps, "legs_learn_log", "legs_learn_log")
    _code = _collect_step_evidence(_steps, "code_learning_stats", "code_learning_stats")
    _defects = _collect_step_evidence(_steps, "self_awareness", "self_awareness")
    _lines = ["[自审报告]", f"一、最近学习情况（最近{_days}天）"]

    _lines.append(f"- 双腿学习日志（legs_learn_log）：共 {len(_legs)} 条")
    if not _legs:
        _lines.append(f"  最近{_days}天无记录——这方面我还没学到，不编造。")
    else:
        for _i, _it in enumerate(_legs[:3], 1):
            _sum = str(_it.get("summary") or "")[:100]
            _path = str(_it.get("path") or "")
            _lines.append(f"  {_i}. {_sum}（{_path}）")

    _lines.append(f"- 代码学习节点（code_learning_stats）：共 {len(_code)} 条")
    if not _code:
        _lines.append(f"  最近{_days}天无代码学习节点——这方面我还没学到，不编造。")
    else:
        for _i, _it in enumerate(_code[:3], 1):
            _sum = str(_it.get("summary") or "")[:100]
            _path = str(_it.get("path") or "")
            _lines.append(f"  {_i}. {_sum}（{_path}）")

    _lines.append("二、推理/代码自审缺陷（SelfInspector medium+）")
    if not _defects:
        _lines.append("本次自审未发现 medium 及以上代码缺陷（或 SelfInspector 未启用/无结果）")
    else:
        for _it in _defects[:5]:
            _pl = _it.get("payload") if isinstance(_it.get("payload"), dict) else {}
            _loc = str(_it.get("path") or "")
            _sev = str(_pl.get("severity") or "P2")
            _itype = str(_pl.get("issue_type") or "other")
            _desc = str(_pl.get("description") or _it.get("summary") or "")[:200]
            _lines.append(f"- {_loc} [{_sev}] {_itype}: {_desc}")

    _gaps = _plan.get("truthful_gaps")
    if isinstance(_gaps, list):
        _gs = [str(_g)[:100] for _g in _gaps[:5] if str(_g or "").strip()]
        if _gs:
            _lines.append("证据缺口：" + "；".join(_gs))
    return _scrub_banned("\n".join(_lines))


_ANCHOR_COLON_RE = re.compile(
    r"((?:[A-Za-z]:)?[A-Za-z0-9_./\\-]+\.py):(\d+)")
_ANCHOR_FILE_LINE_RE = re.compile(
    r'File\s+"([^"]+\.py)"\s*,\s*line\s+(\d+)', re.IGNORECASE)


def extract_code_evidence(question: str, memory_context: str,
                          limit: int = 3) -> list[dict]:
    """只从既有文本抽取 xxx.py:行号 / File "xxx.py", line N 锚点（不读盘不造锚点）。"""
    _lim = _safe_int(limit, 3)
    if _lim <= 0:
        return []
    _lim = min(_lim, 20)
    _text = f"{question or ''}\n{memory_context or ''}"
    _cands: list[tuple] = []
    for _m in _ANCHOR_COLON_RE.finditer(_text):
        _cands.append((_m.start(), _m.group(1), int(_m.group(2)), _m))
    for _m in _ANCHOR_FILE_LINE_RE.finditer(_text):
        _cands.append((_m.start(), _m.group(1), int(_m.group(2)), _m))
    _cands.sort(key=lambda x: x[0])
    _seen: set = set()
    _out: list[dict] = []
    for _start, _path, _line, _m in _cands:
        _key = (_path, _line)
        if _key in _seen:
            continue
        _seen.add(_key)
        _raw = _text[max(0, _start - 20): min(len(_text), _m.end() + 60)]
        _snip = re.sub(r"\s+", " ", _raw).strip()[:120]
        _anchor = f"{_path}:{_line}"
        if _anchor not in _snip:
            _snip = (_anchor + " " + _snip)[:120]
        _out.append({"path": _path, "line": _line, "snippet": _snip})
        if len(_out) >= _lim:
            break
    return _out


def build_code_reasoning_answer(question: str, code_evidence: list[dict], *,
                                code_evidence_count: int = 0) -> str:
    """基于本地代码锚点整理答案；无证据或计数<=0 返回固定诚实句。"""
    _cnt = _safe_int(code_evidence_count, 0)
    if not isinstance(code_evidence, list) or not code_evidence or _cnt <= 0:
        return _HONEST_CODE_REASONING
    _valid: list[tuple] = []
    for _it in code_evidence:
        if not isinstance(_it, dict):
            continue
        _path = str(_it.get("path") or "").strip()
        _line = _it.get("line")
        if not _path or isinstance(_line, bool):
            continue
        try:
            _ln = int(_line)
        except (TypeError, ValueError, OverflowError) as _e:
            _LOG.debug("build_code_reasoning_answer line invalid: %s",
                       type(_e).__name__)
            continue
        if _ln <= 0:
            continue
        _snip = str(_it.get("snippet") or "").replace("\n", " ")[:120]
        _valid.append((_path, _ln, _snip))
        if len(_valid) >= 3:
            break
    if not _valid:
        return _HONEST_CODE_REASONING
    _lines = ["[代码推理·本地证据]"]
    for _i, (_path, _ln, _snip) in enumerate(_valid, 1):
        _tail = f" — {_snip}" if _snip else ""
        _lines.append(f"{_i}. {_path}:{_ln}{_tail}")
    _lines.append("仅基于以上本地代码证据整理，未调用外部模型。")
    return _scrub_banned("\n".join(_lines))
