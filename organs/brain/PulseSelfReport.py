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


# ============================================================
# ★493.485 A203-P0 自述总线一：只读事实层（严格追加，不改旧函数）
# ============================================================
import hashlib as _m49485_hashlib
import json as _m49485_json

_M49485_SCHEMA_VERSION = "self_report/1"
_M49485_FACT_KEYS = (
    "health.overall",
    "health.weakest_dimension",
    "health.issues_count",
    "scan.raw.total",
    "scan.raw.high",
    "scan.raw.medium",
    "scan.raw.low",
    "problem_pool.total",
    "problem_pool.by_status",
    "problem_pool.verified",
    "problem_pool.fixed",
    "problem_pool.claimed",
    "problem_pool.evidence_coverage",
    "self_check.confirmed_defects",
    "quality.historical",
    "patch_queue.total",
    "patch_queue.pending",
    "patch_queue.pending_high",
    "patch_queue.verified",
    "patch_queue.approved",
    "patch_queue.invalid_approved",
    "repair_funnel.24h",
    "repair_funnel.7d",
    "learning.code_learning",
    "learning.verify_feedback",
    "identity.session",
    "identity.presence_global",
    "session.scope",
)
_M49485_STATUSES = ("confirmed", "derived", "assumed", "unknown", "stale", "downgraded")
_M49485_CONFIDENCES = ("high", "medium", "low", "none")
_M49485_REL = {
    "health": "data/monitor/health_snapshot.json",
    "pending": "data/patches/pending_patches.json",
    "funnel": "data/reports/evolution/repair_funnel.jsonl",
    "quality": "data/evolution/patch_quality_report.json",
    "verify_feedback": "data/evolution/verify_feedback_ledger.json",
    "code_review_dir": "data/reports/code_review",
    "audit_dir": "data/reports/audit",
}
_M49485_KEY_SOURCE = {
    "health.overall": "health",
    "health.weakest_dimension": "health",
    "health.issues_count": "health",
    "scan.raw.total": "scan",
    "scan.raw.high": "scan",
    "scan.raw.medium": "scan",
    "scan.raw.low": "scan",
    "problem_pool.total": "audit",
    "problem_pool.by_status": "audit",
    "problem_pool.verified": "audit",
    "problem_pool.fixed": "audit",
    "problem_pool.claimed": "audit",
    "problem_pool.evidence_coverage": "audit",
    "self_check.confirmed_defects": "audit",
    "quality.historical": "quality",
    "patch_queue.total": "pending",
    "patch_queue.pending": "pending",
    "patch_queue.pending_high": "pending",
    "patch_queue.verified": "pending",
    "patch_queue.approved": "pending",
    "patch_queue.invalid_approved": "pending",
    "repair_funnel.24h": "funnel",
    "repair_funnel.7d": "funnel",
    "learning.code_learning": "health",
    "learning.verify_feedback": "verify_feedback",
    "identity.session": "session",
    "identity.presence_global": "health",
    "session.scope": "session",
}


def _m49485_note_exc(_e: Any) -> str:
    """异常收敛为文本（不写日志/不落盘/不抛）；CW2 非静默调用点。"""
    return "%s: %s" % (type(_e).__name__, _e)


def _m49485_warn(ctx: dict, msg: str) -> None:
    _w = ctx.get("warnings")
    if not isinstance(_w, list):
        return
    _s = str(msg or "")
    if _s and _s not in _w:
        _w.append(_s)


def _m49485_iso(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(ts)))
    except (OverflowError, OSError, ValueError, TypeError) as _e:
        _m49485_note_exc(_e)
        return ""


def _m49485_to_ts(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            _f = float(value)
        except (TypeError, ValueError, OverflowError) as _e:
            _m49485_note_exc(_e)
            return None
        return _f if math.isfinite(_f) else None
    if not isinstance(value, str):
        return None
    _s = value.strip()
    if not _s:
        return None
    try:
        _f = float(_s)
        return _f if math.isfinite(_f) else None
    except (TypeError, ValueError, OverflowError) as _e:
        _m49485_note_exc(_e)
    for _fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return float(time.mktime(time.strptime(_s[:19], _fmt)))
        except (ValueError, OverflowError, TypeError) as _e:
            _m49485_note_exc(_e)
            continue
    return None


def _m49485_startup_head() -> str:
    try:
        import config as _m49485_cfg
        _v = getattr(_m49485_cfg, "BOOT_HEAD", "")
    except Exception as _e:
        _m49485_note_exc(_e)
        return "unknown"
    _s = str(_v or "").strip()
    return _s or "unknown"


def _m49485_flag_on() -> bool:
    try:
        import config as _m49485_cfg
        return bool(getattr(_m49485_cfg, "M49485_SELF_REPORT_BUS", False))
    except Exception as _e:
        _m49485_note_exc(_e)
        return False


def _m49485_make_fact(ctx: dict, *, value: Any = None, unit: str | None = None,
                      status: str = "unknown", confidence: str = "none",
                      source: str = "", source_path: str = "",
                      source_ts: float | None = None,
                      denominator: str | None = None,
                      coverage: float | None = None,
                      caveats: list | None = None,
                      evidence_ref: str | None = None,
                      error: str | None = None) -> dict:
    _ts = _m49485_to_ts(source_ts)
    if _ts is not None:
        _as_of = _m49485_iso(_ts)
    else:
        _as_of = str(ctx.get("generated_at") or "")
    return {
        "value": value,
        "unit": unit,
        "status": status if status in _M49485_STATUSES else "unknown",
        "confidence": confidence if confidence in _M49485_CONFIDENCES else "none",
        "source": str(source or ""),
        "source_path": str(source_path or ""),
        "source_ts": _ts,
        "as_of": _as_of,
        "denominator": denominator,
        "coverage": coverage,
        "caveats": [str(x) for x in (caveats or [])],
        "evidence_ref": evidence_ref,
        "error": error,
    }


def _m49485_unknown_fact(ctx: dict, key: str, *, source: str = "",
                         source_path: str = "", error: str = "unknown",
                         caveats: list | None = None,
                         source_ts: float | None = None) -> dict:
    _cav = list(caveats or [])
    return _m49485_make_fact(
        ctx, value=None, unit=None, status="unknown", confidence="none",
        source=source, source_path=source_path, source_ts=source_ts,
        denominator=None, coverage=None, caveats=_cav, evidence_ref=None,
        error=str(error or "unknown"))


def _m49485_resolve(ctx: dict, rel: str) -> tuple[str, bool]:
    _target = os.path.realpath(os.path.join(ctx["root"], *rel.split("/")))
    _rn = os.path.normcase(ctx["root_real"])
    _tn = os.path.normcase(_target)
    _inside = (_tn == _rn or _tn.startswith(_rn + os.sep))
    return _target, _inside


def _m49485_read_source(ctx: dict, name: str, rel: str, kind: str = "json") -> dict:
    _cache = ctx["read_cache"]
    if rel in _cache:
        return _cache[rel]
    _entry: dict = {"ok": False, "error": "", "name": name, "rel": rel,
                    "kind": kind, "ref": None, "text": None, "mtime": None}
    try:
        _target, _inside = _m49485_resolve(ctx, rel)
    except Exception as _e:
        _m49485_warn(ctx, "path_check_error:%s:%s" % (rel, _m49485_note_exc(_e)))
        _entry["error"] = "path_check_error:" + _m49485_note_exc(_e)
        _cache[rel] = _entry
        return _entry
    if not _inside:
        _m49485_warn(ctx, "source_outside_root:%s" % rel)
        _entry["error"] = "path_outside_root"
        _cache[rel] = _entry
        return _entry
    if not os.path.exists(_target):
        _m49485_warn(ctx, "source_missing:%s" % rel)
        _entry["error"] = "file_not_found"
        _cache[rel] = _entry
        return _entry
    if not os.path.isfile(_target):
        _m49485_warn(ctx, "source_not_file:%s" % rel)
        _entry["error"] = "not_file"
        _cache[rel] = _entry
        return _entry
    try:
        with open(_target, "rb") as _f:
            _data = _f.read()
        _st = os.stat(_target)
        _entry["mtime"] = float(_st.st_mtime)
    except OSError as _e:
        _m49485_warn(ctx, "source_read_error:%s:%s" % (rel, _m49485_note_exc(_e)))
        _entry["error"] = _m49485_note_exc(_e)
        _cache[rel] = _entry
        return _entry
    _sha = _m49485_hashlib.sha256(_data).hexdigest()
    _ref = {"name": name, "path": rel, "kind": kind,
            "read_at": ctx["generated_at"], "source_ts": None,
            "sha256": _sha, "readonly": True}
    _entry["ref"] = _ref
    ctx["sources"].append(_ref)
    try:
        _entry["text"] = _data.decode("utf-8")
        _entry["ok"] = True
    except UnicodeDecodeError as _e_dec:
        _m49485_warn(ctx, "source_decode_error:%s:%s" % (rel, _m49485_note_exc(_e_dec)))
        _entry["error"] = _m49485_note_exc(_e_dec)
        _entry["ok"] = False
    _cache[rel] = _entry
    return _entry


def _m49485_load_json(ctx: dict, entry: dict) -> tuple[Any, str]:
    if entry.get("_m49485_json_loaded"):
        return entry.get("_m49485_json"), str(entry.get("_m49485_json_error") or "")
    entry["_m49485_json_loaded"] = True
    if not entry.get("ok"):
        _err = str(entry.get("error") or "source_unavailable")
        entry["_m49485_json_error"] = _err
        return None, _err
    try:
        _obj = _m49485_json.loads(entry.get("text") or "")
    except ValueError as _e:
        _m49485_warn(ctx, "json_error:%s:%s" % (entry.get("rel", ""), _m49485_note_exc(_e)))
        _err = _m49485_note_exc(_e)
        entry["_m49485_json_error"] = _err
        return None, _err
    entry["_m49485_json"] = _obj
    entry["_m49485_json_error"] = ""
    return _obj, ""


def _m49485_set_ref_ts(entry: dict, ts: Any) -> None:
    _t = _m49485_to_ts(ts)
    _ref = entry.get("ref")
    if _t is not None and isinstance(_ref, dict):
        _ref["source_ts"] = _t


def _m49485_latest_in_dir(ctx: dict, key: str, rel_dir: str,
                          prefix: str, suffix: str) -> dict:
    _lk = ("dir", key)
    if _lk in ctx["listed"]:
        return ctx["listed"][_lk]
    _res: dict = {"rel": None, "error": ""}
    try:
        _abs_dir, _inside = _m49485_resolve(ctx, rel_dir)
    except Exception as _e:
        _m49485_warn(ctx, "dir_path_error:%s:%s" % (rel_dir, _m49485_note_exc(_e)))
        _res["error"] = "path_check_error:" + _m49485_note_exc(_e)
        ctx["listed"][_lk] = _res
        return _res
    if not _inside:
        _m49485_warn(ctx, "dir_outside_root:%s" % rel_dir)
        _res["error"] = "path_outside_root"
        ctx["listed"][_lk] = _res
        return _res
    try:
        _names = os.listdir(_abs_dir)
    except OSError as _e:
        _m49485_warn(ctx, "listdir_error:%s:%s" % (rel_dir, _m49485_note_exc(_e)))
        _res["error"] = "dir_unreadable:" + _m49485_note_exc(_e)
        ctx["listed"][_lk] = _res
        return _res
    _cands = sorted([str(_n) for _n in _names
                     if isinstance(_n, str)
                     and _n.startswith(prefix) and _n.endswith(suffix)])
    if not _cands:
        _m49485_warn(ctx, "no_latest_file:%s/%s*%s" % (rel_dir, prefix, suffix))
        _res["error"] = "no_file"
        ctx["listed"][_lk] = _res
        return _res
    _res["rel"] = rel_dir + "/" + _cands[-1]
    ctx["listed"][_lk] = _res
    return _res


def _m49485_health_state(ctx: dict) -> dict:
    if "_m49485_health" in ctx:
        return ctx["_m49485_health"]
    _rel = _M49485_REL["health"]
    _entry = _m49485_read_source(ctx, "health_snapshot", _rel, "json")
    _hs: dict = {"entry": _entry, "data": None, "error": "", "ts": None,
                 "age": None, "stale": False, "stale_note": ""}
    if not _entry.get("ok"):
        _hs["error"] = str(_entry.get("error") or "source_unavailable")
        ctx["_m49485_health"] = _hs
        return _hs
    _obj, _err = _m49485_load_json(ctx, _entry)
    if _err:
        _hs["error"] = _err
        ctx["_m49485_health"] = _hs
        return _hs
    if not isinstance(_obj, dict):
        _hs["error"] = "bad_json_type:%s" % type(_obj).__name__
        _m49485_warn(ctx, "health_bad_type:%s" % _hs["error"])
        ctx["_m49485_health"] = _hs
        return _hs
    _hs["data"] = _obj
    _ts = _m49485_to_ts(_obj.get("timestamp"))
    _hs["ts"] = _ts
    _m49485_set_ref_ts(_entry, _ts)
    _now = float(ctx["now"])
    _ttl = float(ctx["ttl_s"])
    if _ts is not None:
        if _ts > _now:
            _hs["age"] = float(_ts - _now)
            _hs["stale"] = _hs["age"] > _ttl
            if _hs["stale"]:
                _hs["stale_note"] = (
                    "健康快照时间戳在未来约 %.0fs 超过 ttl_s=%g"
                    % (_hs["age"], _ttl))
        else:
            _hs["age"] = float(_now - _ts)
            _hs["stale"] = _hs["age"] > _ttl
            if _hs["stale"]:
                _hs["stale_note"] = (
                    "健康快照年龄约 %.0fs 超过 ttl_s=%g"
                    % (_hs["age"], _ttl))
    ctx["_m49485_health"] = _hs
    return _hs


def _m49485_health_fact_args(hs: dict, caveats: list) -> dict:
    if hs.get("stale"):
        _cav = list(caveats) + [str(hs.get("stale_note") or "")]
        return {"status": "stale", "confidence": "low", "caveats": _cav}
    return {"status": "derived", "confidence": "medium", "caveats": list(caveats)}


def _m49485_health_overall(ctx: dict) -> dict:
    _hs = _m49485_health_state(ctx)
    _rel = _M49485_REL["health"]
    if _hs["data"] is None:
        return _m49485_unknown_fact(
            ctx, "health.overall", source="health_snapshot", source_path=_rel,
            error=_hs["error"] or "health_unavailable", source_ts=_hs["ts"])
    _obj = _hs["data"]
    _label = _obj.get("gate_label")
    if not (isinstance(_label, str) and _label.strip()):
        _hb = _obj.get("heartbeat")
        _label = _hb.get("status") if isinstance(_hb, dict) else None
    if not (isinstance(_label, str) and _label.strip()):
        return _m49485_unknown_fact(
            ctx, "health.overall", source="health_snapshot", source_path=_rel,
            error="health_status_missing", source_ts=_hs["ts"],
            caveats=["gate_label 与 heartbeat.status 均缺失"])
    _cav = ["只读健康快照的 gate_label/heartbeat 状态，不是医学式健康结论"]
    _args = _m49485_health_fact_args(_hs, _cav)
    _ev = "proc_gen=%s;pid=%s;beat_count=%s" % (
        _obj.get("proc_gen", ""), _obj.get("pid", ""), _obj.get("beat_count", ""))
    return _m49485_make_fact(
        ctx, value=str(_label), unit=None, source="health_snapshot",
        source_path=_rel, source_ts=_hs["ts"], denominator=None, coverage=None,
        evidence_ref=_ev, error=None, **_args)


def _m49485_health_weakest(ctx: dict) -> dict:
    _hs = _m49485_health_state(ctx)
    _rel = _M49485_REL["health"]
    if _hs["data"] is None:
        return _m49485_unknown_fact(
            ctx, "health.weakest_dimension", source="health_snapshot",
            source_path=_rel, error=_hs["error"] or "health_unavailable",
            source_ts=_hs["ts"])
    _obj = _hs["data"]
    _ho = _obj.get("homeostasis")
    _levels = _ho.get("levels") if isinstance(_ho, dict) else None
    if not isinstance(_levels, dict) or not _levels:
        return _m49485_unknown_fact(
            ctx, "health.weakest_dimension", source="health_snapshot",
            source_path=_rel, error="homeostasis_levels_missing",
            source_ts=_hs["ts"])
    _nums: dict = {}
    _levels_out: dict = {}
    for _k, _v in _levels.items():
        _levels_out[str(_k)] = int(_v) if (
            isinstance(_v, (int, float)) and not isinstance(_v, bool)) else _v
        if isinstance(_v, bool) or not isinstance(_v, (int, float)):
            continue
        if math.isfinite(float(_v)):
            _nums[str(_k)] = float(_v)
    if not _nums:
        return _m49485_unknown_fact(
            ctx, "health.weakest_dimension", source="health_snapshot",
            source_path=_rel, error="homeostasis_levels_no_numeric",
            source_ts=_hs["ts"])
    _maxv = max(_nums.values())
    _dim = sorted([k for k, v in _nums.items() if v == _maxv])[0]
    _value = {"dimension": _dim, "level": int(_maxv), "levels": _levels_out}
    _cav = ["由 homeostasis.levels 最大等级推导，非因果结论"]
    _args = _m49485_health_fact_args(_hs, _cav)
    return _m49485_make_fact(
        ctx, value=_value, unit=None, source="health_snapshot",
        source_path=_rel, source_ts=_hs["ts"],
        denominator="dimensions=%d" % len(_levels), coverage=None,
        evidence_ref="homeostasis.levels[%s]=%s" % (_dim, _levels.get(_dim)),
        error=None, **_args)


def _m49485_health_issues(ctx: dict) -> dict:
    _hs = _m49485_health_state(ctx)
    _rel = _M49485_REL["health"]
    if _hs["data"] is None:
        return _m49485_unknown_fact(
            ctx, "health.issues_count", source="health_snapshot",
            source_path=_rel, error=_hs["error"] or "health_unavailable",
            source_ts=_hs["ts"])
    _obj = _hs["data"]
    _alerts = _obj.get("controller_audit_alerts")
    _ho = _obj.get("homeostasis")
    _devs = _ho.get("deviations") if isinstance(_ho, dict) else None
    _a = len(_alerts) if isinstance(_alerts, list) else None
    _d = len(_devs) if isinstance(_devs, list) else None
    if _a is None and _d is None:
        return _m49485_unknown_fact(
            ctx, "health.issues_count", source="health_snapshot",
            source_path=_rel, error="alerts_and_deviations_missing",
            source_ts=_hs["ts"])
    _cav = ["只统计快照内 controller_audit_alerts 与 homeostasis.deviations 之和，不等于全部健康问题"]
    if _a is None:
        _cav.append("controller_audit_alerts 字段缺失，按 0 计")
        _a = 0
    if _d is None:
        _cav.append("homeostasis.deviations 字段缺失，按 0 计")
        _d = 0
    _args = _m49485_health_fact_args(_hs, _cav)
    return _m49485_make_fact(
        ctx, value=int(_a + _d), unit="条", source="health_snapshot",
        source_path=_rel, source_ts=_hs["ts"],
        denominator="alerts=%d,deviations=%d" % (_a, _d), coverage=None,
        evidence_ref="alerts=%d;deviations=%d" % (_a, _d),
        error=None, **_args)


def _m49485_scan_state(ctx: dict) -> dict:
    if "_m49485_scan" in ctx:
        return ctx["_m49485_scan"]
    _st: dict = {"entry": None, "data": None, "error": "", "ts": None,
                 "rel": None, "items": None}
    _lf = _m49485_latest_in_dir(
        ctx, "scan", _M49485_REL["code_review_dir"], "run_", ".json")
    if _lf["error"]:
        _st["error"] = _lf["error"]
        ctx["_m49485_scan"] = _st
        return _st
    _rel = str(_lf["rel"])
    _st["rel"] = _rel
    _entry = _m49485_read_source(ctx, "code_review_run", _rel, "json")
    _st["entry"] = _entry
    if not _entry.get("ok"):
        _st["error"] = str(_entry.get("error") or "source_unavailable")
        ctx["_m49485_scan"] = _st
        return _st
    _obj, _err = _m49485_load_json(ctx, _entry)
    if _err:
        _st["error"] = _err
        ctx["_m49485_scan"] = _st
        return _st
    if not isinstance(_obj, dict):
        _st["error"] = "bad_json_type:%s" % type(_obj).__name__
        ctx["_m49485_scan"] = _st
        return _st
    _st["data"] = _obj
    _ts = _m49485_to_ts(_obj.get("generated_at"))
    _st["ts"] = _ts
    _m49485_set_ref_ts(_entry, _ts)
    if isinstance(_obj.get("items"), list):
        _st["items"] = _obj["items"]
    ctx["_m49485_scan"] = _st
    return _st


def _m49485_scan_norm_sev(raw: Any) -> str:
    _s = str(raw or "").strip().lower()
    if _s in ("high", "critical"):
        return "high"
    if _s in ("medium", "warning"):
        return "medium"
    if _s in ("low", "info"):
        return "low"
    return ""


def _m49485_scan_common(ctx: dict, key: str) -> tuple[dict, dict]:
    _st = _m49485_scan_state(ctx)
    _rel = _st.get("rel") or ""
    if _st["data"] is None:
        return _st, _m49485_unknown_fact(
            ctx, key, source="code_review_run", source_path=_rel,
            error=_st["error"] or "scan_unavailable", source_ts=_st["ts"],
            caveats=["最新 run_*.json 不可用则不回落旧文件"])
    _obj = _st["data"]
    _cv = str(_obj.get("code_version", ""))
    _crv = str(_obj.get("criteria_version", ""))
    _cav = ["扫描器原始候选，不是已确认缺陷；high/medium/low 是扫描器标签，未逐条证实",
            "code_version=%s; criteria_version=%s" % (_cv, _crv)]
    _items_scan = _st.get("items")
    _unclassified = 0
    if isinstance(_items_scan, list):
        for _it_scan in _items_scan:
            if (isinstance(_it_scan, dict)
                    and not _m49485_scan_norm_sev(_it_scan.get("severity"))):
                _unclassified += 1
    if _unclassified > 0:
        _cav.append(
            "存在 %d 条 severity 未归类（未计入 high/medium/low）；total 以 items 为准"
            % _unclassified)
    _ev = "run_id=%s;code_version=%s;criteria_version=%s" % (
        _obj.get("run_id", ""), _cv, _crv)
    _base = {
        "source": "code_review_run",
        "source_path": _rel,
        "source_ts": _st["ts"],
        "caveats": _cav,
        "evidence_ref": _ev,
        "status": "derived",
        "confidence": "medium",
    }
    return _st, _base


def _m49485_scan_total(ctx: dict) -> dict:
    _st, _base = _m49485_scan_common(ctx, "scan.raw.total")
    if _st["data"] is None:
        return _base
    _obj = _st["data"]
    _items = _st["items"]
    if isinstance(_items, list):
        _total = len(_items)
    else:
        _ic = _obj.get("item_count")
        if isinstance(_ic, int) and not isinstance(_ic, bool):
            _total = _ic
        else:
            return _m49485_unknown_fact(
                ctx, "scan.raw.total", source=_base["source"],
                source_path=_base["source_path"], source_ts=_base["source_ts"],
                error="items_and_item_count_missing",
                caveats=_base["caveats"])
    return _m49485_make_fact(
        ctx, value=int(_total), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="items=%d" % int(_total), coverage=None,
        caveats=_base["caveats"], evidence_ref=_base["evidence_ref"],
        status=_base["status"], confidence=_base["confidence"], error=None)


def _m49485_scan_sev(ctx: dict, key: str, sev_name: str) -> dict:
    _st, _base = _m49485_scan_common(ctx, key)
    if _st["data"] is None:
        return _base
    _items = _st["items"]
    if not isinstance(_items, list):
        return _m49485_unknown_fact(
            ctx, key, source=_base["source"], source_path=_base["source_path"],
            source_ts=_base["source_ts"], error="items_missing",
            caveats=_base["caveats"])
    _cnt = {"high": 0, "medium": 0, "low": 0}
    for _it in _items:
        if not isinstance(_it, dict):
            continue
        _n = _m49485_scan_norm_sev(_it.get("severity"))
        if _n in _cnt:
            _cnt[_n] += 1
    return _m49485_make_fact(
        ctx, value=int(_cnt[sev_name]), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="items=%d" % len(_items), coverage=None,
        caveats=_base["caveats"], evidence_ref=_base["evidence_ref"],
        status=_base["status"], confidence=_base["confidence"], error=None)


def _m49485_scan_high(ctx: dict) -> dict:
    return _m49485_scan_sev(ctx, "scan.raw.high", "high")


def _m49485_scan_medium(ctx: dict) -> dict:
    return _m49485_scan_sev(ctx, "scan.raw.medium", "medium")


def _m49485_scan_low(ctx: dict) -> dict:
    return _m49485_scan_sev(ctx, "scan.raw.low", "low")


def _m49485_audit_state(ctx: dict) -> dict:
    if "_m49485_audit" in ctx:
        return ctx["_m49485_audit"]
    _st: dict = {"entry": None, "data": None, "error": "", "ts": None,
                 "rel": None, "entries": None, "status_counts": None,
                 "total": None}
    _lf = _m49485_latest_in_dir(
        ctx, "audit", _M49485_REL["audit_dir"], "audit_", ".json")
    if _lf["error"]:
        _st["error"] = _lf["error"]
        ctx["_m49485_audit"] = _st
        return _st
    _rel = str(_lf["rel"])
    _st["rel"] = _rel
    _entry = _m49485_read_source(ctx, "audit_pool_snapshot", _rel, "json")
    _st["entry"] = _entry
    if not _entry.get("ok"):
        _st["error"] = str(_entry.get("error") or "source_unavailable")
        ctx["_m49485_audit"] = _st
        return _st
    _obj, _err = _m49485_load_json(ctx, _entry)
    if _err:
        _st["error"] = _err
        ctx["_m49485_audit"] = _st
        return _st
    if not isinstance(_obj, dict):
        _st["error"] = "bad_json_type:%s" % type(_obj).__name__
        ctx["_m49485_audit"] = _st
        return _st
    _st["data"] = _obj
    _ts = _m49485_to_ts(_obj.get("generated_at"))
    _st["ts"] = _ts
    _m49485_set_ref_ts(_entry, _ts)
    if isinstance(_obj.get("entries"), list):
        _st["entries"] = _obj["entries"]
        _st["total"] = len(_obj["entries"])
    else:
        _te = _obj.get("total_entries")
        if isinstance(_te, int) and not isinstance(_te, bool):
            _st["total"] = _te
    if isinstance(_obj.get("status_counts"), dict):
        _st["status_counts"] = _obj["status_counts"]
    ctx["_m49485_audit"] = _st
    return _st


def _m49485_audit_common(ctx: dict, key: str) -> tuple[dict, dict]:
    _st = _m49485_audit_state(ctx)
    _rel = _st.get("rel") or ""
    if _st["data"] is None:
        return _st, _m49485_unknown_fact(
            ctx, key, source="audit_pool_snapshot", source_path=_rel,
            error=_st["error"] or "audit_unavailable", source_ts=_st["ts"],
            caveats=["最新 audit_*.json 不可用则不回落旧文件"])
    _obj = _st["data"]
    _cav = ["问题池存量，不是扫描原始候选，不能与 scan.raw 当同一本账"]
    _ev = "schema=%s;snapshot_day=%s;code_version=%s;criteria_version=%s" % (
        _obj.get("schema", ""), _obj.get("snapshot_day", ""),
        _obj.get("code_version", ""), _obj.get("criteria_version", ""))
    _base = {
        "source": "audit_pool_snapshot",
        "source_path": _rel,
        "source_ts": _st["ts"],
        "caveats": _cav,
        "evidence_ref": _ev,
        "status": "derived",
        "confidence": "medium",
    }
    return _st, _base


def _m49485_audit_total(ctx: dict) -> dict:
    _st, _base = _m49485_audit_common(ctx, "problem_pool.total")
    if _st["data"] is None:
        return _base
    if _st.get("total") is None:
        return _m49485_unknown_fact(
            ctx, "problem_pool.total", source=_base["source"],
            source_path=_base["source_path"], source_ts=_base["source_ts"],
            error="total_missing", caveats=_base["caveats"])
    _total = int(_st["total"])
    return _m49485_make_fact(
        ctx, value=_total, unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="total=%d" % _total, coverage=None,
        caveats=_base["caveats"], evidence_ref=_base["evidence_ref"],
        status=_base["status"], confidence=_base["confidence"], error=None)


def _m49485_audit_status_map(ctx: dict) -> dict:
    _st = _m49485_audit_state(ctx)
    _rel = _st.get("rel") or ""
    if _st["data"] is None:
        return {"ok": False, "value": None, "total": None, "rel": _rel,
                "ts": _st.get("ts"), "error": _st["error"] or "audit_unavailable"}
    if isinstance(_st["entries"], list):
        _map: dict = {}
        for _e in _st["entries"]:
            _s = str(_e.get("status") or "open") if isinstance(_e, dict) else "open"
            _map[_s] = _map.get(_s, 0) + 1
        return {"ok": True, "value": _map, "total": len(_st["entries"]),
                "rel": _rel, "ts": _st.get("ts"), "error": ""}
    _sc = _st.get("status_counts")
    if isinstance(_sc, dict):
        _map = {}
        for _k, _v in _sc.items():
            if isinstance(_v, (int, float)) and not isinstance(_v, bool):
                _map[str(_k)] = int(_v)
            else:
                _map[str(_k)] = 0
        _tot = _st.get("total")
        if not isinstance(_tot, int) or isinstance(_tot, bool):
            _tot = sum(_map.values())
        return {"ok": True, "value": _map, "total": int(_tot),
                "rel": _rel, "ts": _st.get("ts"), "error": ""}
    return {"ok": False, "value": None, "total": _st.get("total"),
            "rel": _rel, "ts": _st.get("ts"), "error": "status_counts_missing"}


def _m49485_pool_by_status(ctx: dict) -> dict:
    _st = _m49485_audit_state(ctx)
    _rel = _st.get("rel") or ""
    if _st["data"] is None:
        return _m49485_unknown_fact(
            ctx, "problem_pool.by_status", source="audit_pool_snapshot",
            source_path=_rel, error=_st["error"] or "audit_unavailable",
            source_ts=_st["ts"],
            caveats=["最新 audit_*.json 不可用则不回落旧文件"])
    _sm = _m49485_audit_status_map(ctx)
    if not _sm["ok"]:
        return _m49485_unknown_fact(
            ctx, "problem_pool.by_status", source="audit_pool_snapshot",
            source_path=_rel, error=_sm["error"] or "status_missing",
            source_ts=_st["ts"])
    _cav = ["问题池存量，不是扫描原始候选，不能与 scan.raw 当同一本账",
            "claimed 不等于已修复/已行动"]
    _obj = _st["data"]
    _ev = "schema=%s;snapshot_day=%s;code_version=%s;criteria_version=%s" % (
        _obj.get("schema", ""), _obj.get("snapshot_day", ""),
        _obj.get("code_version", ""), _obj.get("criteria_version", ""))
    return _m49485_make_fact(
        ctx, value=dict(_sm["value"]), unit=None,
        source="audit_pool_snapshot", source_path=_rel,
        source_ts=_st["ts"],
        denominator="total=%d" % int(_sm["total"] or 0), coverage=None,
        caveats=_cav, evidence_ref=_ev, status="derived",
        confidence="medium", error=None)


def _m49485_pool_status_count(ctx: dict, key: str, status_name: str) -> dict:
    _st = _m49485_audit_state(ctx)
    _rel = _st.get("rel") or ""
    if _st["data"] is None:
        return _m49485_unknown_fact(
            ctx, key, source="audit_pool_snapshot", source_path=_rel,
            error=_st["error"] or "audit_unavailable", source_ts=_st["ts"],
            caveats=["最新 audit_*.json 不可用则不回落旧文件"])
    _sm = _m49485_audit_status_map(ctx)
    if not _sm["ok"]:
        return _m49485_unknown_fact(
            ctx, key, source="audit_pool_snapshot", source_path=_rel,
            error=_sm["error"] or "status_missing", source_ts=_st["ts"])
    _val = int((_sm["value"] or {}).get(status_name, 0))
    _cav = ["问题池存量，不是扫描原始候选，不能与 scan.raw 当同一本账",
            "verified 才计已验证；fixed 不等于 verified/已修复；claimed 不等于已行动"]
    _obj = _st["data"]
    _ev = "schema=%s;snapshot_day=%s;code_version=%s;criteria_version=%s" % (
        _obj.get("schema", ""), _obj.get("snapshot_day", ""),
        _obj.get("code_version", ""), _obj.get("criteria_version", ""))
    return _m49485_make_fact(
        ctx, value=_val, unit="条", source="audit_pool_snapshot",
        source_path=_rel, source_ts=_st["ts"],
        denominator="total=%d" % int(_sm["total"] or 0), coverage=None,
        caveats=_cav, evidence_ref=_ev, status="derived",
        confidence="medium", error=None)


def _m49485_pool_verified(ctx: dict) -> dict:
    return _m49485_pool_status_count(ctx, "problem_pool.verified", "verified")


def _m49485_pool_fixed(ctx: dict) -> dict:
    return _m49485_pool_status_count(ctx, "problem_pool.fixed", "fixed")


def _m49485_pool_claimed(ctx: dict) -> dict:
    return _m49485_pool_status_count(ctx, "problem_pool.claimed", "claimed")


def _m49485_pool_ev_coverage(ctx: dict) -> dict:
    _st = _m49485_audit_state(ctx)
    _rel = _st.get("rel") or ""
    if _st["data"] is None:
        return _m49485_unknown_fact(
            ctx, "problem_pool.evidence_coverage",
            source="audit_pool_snapshot", source_path=_rel,
            error=_st["error"] or "audit_unavailable", source_ts=_st["ts"],
            caveats=["最新 audit_*.json 不可用则不回落旧文件"])
    _obj = _st["data"]
    _cav_base = "证据覆盖率=ok/total；ok 表示有可定位行；线索级工具标签不等于证据级；旧文件无 493.484 D1 哈希时按 source_line_state 统计"
    _cav = ["问题池存量，不是扫描原始候选，不能与 scan.raw 当同一本账", _cav_base]
    _cov: dict | None = None
    _ev = "audit.evidence_coverage"
    _ev_ref = "audit.evidence_coverage"
    _top = _obj.get("evidence_coverage")
    if isinstance(_top, dict):
        _ev_ref = "audit.evidence_coverage"
        _vals: dict = {}
        for _k in ("total", "ok", "absent", "unreadable", "missing"):
            _v = _top.get(_k)
            if isinstance(_v, bool) or not isinstance(_v, (int, float)):
                _vals[_k] = 0
            else:
                _vals[_k] = max(0, int(_v))
        _sum = (_vals["ok"] + _vals["absent"]
                + _vals["unreadable"] + _vals["missing"])
        if _vals["total"] != _sum:
            if _top.get("total") is None:
                _vals["total"] = _sum
            else:
                _vals["total"] = _sum
                _cav.append("evidence_coverage 校验和: total 按四项之和=%d 校正" % _sum)
        _cov = _vals
    elif isinstance(_st["entries"], list):
        _ev_ref = "audit.entries.evidence_line_state"
        _vals = {"total": len(_st["entries"]), "ok": 0, "absent": 0,
                 "unreadable": 0, "missing": 0}
        for _e in _st["entries"]:
            _state = ""
            if isinstance(_e, dict):
                _es = _e.get("evidence_line_state")
                if _es in ("ok", "absent", "unreadable"):
                    _state = _es
                else:
                    _att = _e.get("attribution")
                    if isinstance(_att, dict):
                        _as = _att.get("source_line_state")
                        if _as in ("ok", "absent", "unreadable"):
                            _state = _as
            if _state:
                _vals[_state] += 1
            else:
                _vals["missing"] += 1
        _cov = _vals
    if _cov is None:
        return _m49485_unknown_fact(
            ctx, "problem_pool.evidence_coverage",
            source="audit_pool_snapshot", source_path=_rel,
            error="evidence_coverage_missing", source_ts=_st["ts"],
            caveats=_cav)
    _total = int(_cov["total"])
    _coverage = (float(_cov["ok"]) / float(_total)) if _total > 0 else None
    return _m49485_make_fact(
        ctx, value=_cov, unit=None, source="audit_pool_snapshot",
        source_path=_rel, source_ts=_st["ts"],
        denominator="total=%d" % _total, coverage=_coverage,
        caveats=_cav, evidence_ref=_ev_ref, status="derived",
        confidence="medium", error=None)


def _m49485_self_check_confirmed(ctx: dict) -> dict:
    _st = _m49485_audit_state(ctx)
    _rel = _st.get("rel") or ""
    _cav = ["只计问题池 status=verified（人工/测试确认）；扫描候选/claimed/fixed 均不计入；0 表示当前没有已验证缺陷，不等于没有候选"]
    if _st["data"] is None:
        return _m49485_unknown_fact(
            ctx, "self_check.confirmed_defects", source="audit_pool_snapshot",
            source_path=_rel, error=_st["error"] or "audit_unavailable",
            source_ts=_st["ts"], caveats=_cav)
    _sm = _m49485_audit_status_map(ctx)
    if not _sm["ok"]:
        return _m49485_unknown_fact(
            ctx, "self_check.confirmed_defects", source="audit_pool_snapshot",
            source_path=_rel, error=_sm["error"] or "status_missing",
            source_ts=_st["ts"], caveats=_cav)
    _val = int((_sm["value"] or {}).get("verified", 0))
    _obj = _st["data"]
    _ev = "schema=%s;snapshot_day=%s;status=verified" % (
        _obj.get("schema", ""), _obj.get("snapshot_day", ""))
    return _m49485_make_fact(
        ctx, value=_val, unit="条", source="audit_pool_snapshot",
        source_path=_rel, source_ts=_st["ts"],
        denominator="total=%d" % int(_sm["total"] or 0), coverage=None,
        caveats=_cav, evidence_ref=_ev, status="derived",
        confidence="medium", error=None)


def _m49485_quality_fact(ctx: dict) -> dict:
    _rel = _M49485_REL["quality"]
    _entry = _m49485_read_source(ctx, "patch_quality_report", _rel, "json")
    if not _entry.get("ok"):
        return _m49485_unknown_fact(
            ctx, "quality.historical", source="patch_quality_report",
            source_path=_rel, error=str(_entry.get("error") or "source_unavailable"))
    _obj, _err = _m49485_load_json(ctx, _entry)
    if _err:
        return _m49485_unknown_fact(
            ctx, "quality.historical", source="patch_quality_report",
            source_path=_rel, error=_err)
    if not isinstance(_obj, dict):
        return _m49485_unknown_fact(
            ctx, "quality.historical", source="patch_quality_report",
            source_path=_rel, error="bad_json_type:%s" % type(_obj).__name__)
    _summary = _obj.get("summary")
    if not isinstance(_summary, dict):
        return _m49485_unknown_fact(
            ctx, "quality.historical", source="patch_quality_report",
            source_path=_rel, error="summary_missing")
    _gen_raw = _obj.get("generated_at")
    _ts = _m49485_to_ts(_gen_raw)
    _m49485_set_ref_ts(_entry, _ts)
    _keys = ("total", "applied", "verified", "real_effectiveness_computable",
             "real_fix_rate", "verifiable_rate", "fix_rate_gap", "fake_pass",
             "bad", "unverifiable", "not_applied", "avg_score")
    _value = {k: _summary.get(k) for k in _keys}
    _total = _summary.get("total")
    _rec = _summary.get("real_effectiveness_computable")
    _coverage = None
    if (isinstance(_total, (int, float)) and not isinstance(_total, bool)
            and isinstance(_rec, (int, float)) and not isinstance(_rec, bool)
            and float(_total) > 0):
        _coverage = float(_rec) / float(_total)
    _gen_s = str(_gen_raw if _gen_raw is not None else "unknown")
    _cav = ["历史归档（generated_at=%s），不代表当前活跃闭环修复率；引用 real_fix_rate 必须同时报 verifiable_rate/fix_rate_gap，禁止单说 94.44%%" % _gen_s,
            "历史质量报告不是当前修复率；缺失键以 null 保留"]
    _den = "total=%s" % (_total if _total is not None else "None")
    return _m49485_make_fact(
        ctx, value=_value, unit=None, source="patch_quality_report",
        source_path=_rel, source_ts=_ts, denominator=_den,
        coverage=_coverage, caveats=_cav,
        evidence_ref="patch_quality_report.summary", status="derived",
        confidence="medium", error=None)


def _m49485_pending_state(ctx: dict) -> dict:
    if "_m49485_pending" in ctx:
        return ctx["_m49485_pending"]
    _rel = _M49485_REL["pending"]
    _entry = _m49485_read_source(ctx, "pending_patches", _rel, "json")
    _st: dict = {"ok": False, "error": "", "items": None, "rel": _rel,
                 "entry": _entry, "mtime": _entry.get("mtime")}
    if not _entry.get("ok"):
        _st["error"] = str(_entry.get("error") or "source_unavailable")
        ctx["_m49485_pending"] = _st
        return _st
    _obj, _err = _m49485_load_json(ctx, _entry)
    if _err:
        _st["error"] = _err
        ctx["_m49485_pending"] = _st
        return _st
    if not isinstance(_obj, list):
        _st["error"] = "not_a_list:%s" % type(_obj).__name__
        ctx["_m49485_pending"] = _st
        return _st
    _st["ok"] = True
    _st["items"] = _obj
    _m49485_set_ref_ts(_entry, _st.get("mtime"))
    ctx["_m49485_pending"] = _st
    return _st


def _m49485_risk_is_high(item: dict) -> bool:
    _r = str(item.get("risk_level") or "").strip().lower()
    if _r in ("高", "high", "critical"):
        return True
    return str(item.get("m406_risk") or "") == "high"


def _m49485_pending_ids(items: list, pred) -> str | None:
    _ids: list = []
    for _it in items or []:
        if not isinstance(_it, dict):
            continue
        if pred and not pred(_it):
            continue
        _id = _it.get("id")
        if _id is None:
            continue
        _ids.append(str(_id))
    if not _ids:
        return None
    return ",".join(_ids)[:200]


def _m49485_pending_common(ctx: dict, key: str) -> tuple[dict, dict]:
    _st = _m49485_pending_state(ctx)
    if not _st["ok"]:
        return _st, _m49485_unknown_fact(
            ctx, key, source="pending_patches",
            source_path=_st.get("rel") or _M49485_REL["pending"],
            error=_st["error"] or "pending_unavailable")
    _ts = _st.get("mtime")
    _base = {
        "source": "pending_patches",
        "source_path": _st["rel"],
        "source_ts": _ts,
        "caveats": ["pending/高风险只是队列状态，不等于不可修",
                    "只读 pending_patches 元数据计数，不含补丁正文/代码字段"],
        "status": "derived",
        "confidence": "medium",
    }
    return _st, _base


def _m49485_pending_total(ctx: dict) -> dict:
    _st, _base = _m49485_pending_common(ctx, "patch_queue.total")
    if not _st["ok"]:
        return _base
    _items = _st["items"]
    _n = len(_items)
    return _m49485_make_fact(
        ctx, value=int(_n), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="total=%d" % _n, coverage=None,
        caveats=_base["caveats"], evidence_ref=None, status="derived",
        confidence="medium", error=None)


def _m49485_pending_pending(ctx: dict) -> dict:
    _st, _base = _m49485_pending_common(ctx, "patch_queue.pending")
    if not _st["ok"]:
        return _base
    _items = _st["items"]
    _n = sum(1 for _it in _items if isinstance(_it, dict)
             and _it.get("status") == "pending")
    _ev = _m49485_pending_ids(
        _items, lambda _x: _x.get("status") == "pending")
    return _m49485_make_fact(
        ctx, value=int(_n), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="total=%d" % len(_items), coverage=None,
        caveats=_base["caveats"], evidence_ref=_ev, status="derived",
        confidence="medium", error=None)


def _m49485_pending_pending_high(ctx: dict) -> dict:
    _st, _base = _m49485_pending_common(ctx, "patch_queue.pending_high")
    if not _st["ok"]:
        return _base
    _items = _st["items"]
    _pred = lambda _x: (_x.get("status") == "pending"
                        and _m49485_risk_is_high(_x))
    _n = sum(1 for _it in _items if isinstance(_it, dict) and _pred(_it))
    return _m49485_make_fact(
        ctx, value=int(_n), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="pending=%d" % sum(
            1 for _it in _items if isinstance(_it, dict)
            and _it.get("status") == "pending"),
        coverage=None, caveats=_base["caveats"],
        evidence_ref=_m49485_pending_ids(_items, _pred), status="derived",
        confidence="medium", error=None)


def _m49485_pending_verified(ctx: dict) -> dict:
    _st, _base = _m49485_pending_common(ctx, "patch_queue.verified")
    if not _st["ok"]:
        return _base
    _items = _st["items"]
    _pred = lambda _x: _x.get("status") == "verified"
    _n = sum(1 for _it in _items if isinstance(_it, dict) and _pred(_it))
    _cav = ["verified≠approved≠已应用；外审 P1-01/EXT-02-04：TestGenerator 异常/不可用或空补丁可能仍 passed=True/ok=True，根因未修前 verified 不计 confirmed"]
    return _m49485_make_fact(
        ctx, value=int(_n), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="total=%d" % len(_items), coverage=None,
        caveats=_cav, evidence_ref=_m49485_pending_ids(_items, _pred),
        status="downgraded", confidence="low", error=None)


def _m49485_is_human_approved(item: dict) -> bool:
    if item.get("approved") is not True:
        return False
    if str(item.get("approved_source") or "") != "human":
        return False
    if item.get("auto_approved") is True or item.get("auto_released") is True:
        return False
    return True


def _m49485_pending_approved(ctx: dict) -> dict:
    _st, _base = _m49485_pending_common(ctx, "patch_queue.approved")
    if not _st["ok"]:
        return _base
    _items = _st["items"]
    _n = sum(1 for _it in _items if isinstance(_it, dict)
             and _m49485_is_human_approved(_it))
    _cav = ["只有人工正面批准才计 approved；严格不把 verified 当 approved、不贴补丁正文"]
    if _n == 0:
        _cav.append("当前缺少人工正面批准证据（approved=0，approved_source=human 且无 auto 标记的人工批准为 0）")
    return _m49485_make_fact(
        ctx, value=int(_n), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="total=%d" % len(_items), coverage=None,
        caveats=_cav,
        evidence_ref=_m49485_pending_ids(
            _items, _m49485_is_human_approved),
        status="derived", confidence="medium", error=None)


def _m49485_pending_invalid_approved(ctx: dict) -> dict:
    _st, _base = _m49485_pending_common(ctx, "patch_queue.invalid_approved")
    if not _st["ok"]:
        return _base
    _items = _st["items"]
    _pred = lambda _x: (_x.get("approved") is True
                        and not _m49485_is_human_approved(_x))
    _n = sum(1 for _it in _items if isinstance(_it, dict) and _pred(_it))
    _cav = ["只有人工正面批准才计 approved；严格不把 verified 当 approved、不贴补丁正文",
            "invalid_approved 为 approved=True 但缺 approved_source=human 或带 auto 标记的条目（fail-closed）"]
    return _m49485_make_fact(
        ctx, value=int(_n), unit="条", source=_base["source"],
        source_path=_base["source_path"], source_ts=_base["source_ts"],
        denominator="total=%d" % len(_items), coverage=None,
        caveats=_cav, evidence_ref=_m49485_pending_ids(_items, _pred),
        status="derived", confidence="medium", error=None)


def _m49485_funnel_state(ctx: dict) -> dict:
    if "_m49485_funnel" in ctx:
        return ctx["_m49485_funnel"]
    _rel = _M49485_REL["funnel"]
    _entry = _m49485_read_source(ctx, "repair_funnel", _rel, "jsonl")
    _st: dict = {"ok": False, "error": "", "rows": [], "max_at": None,
                 "parse_errors": 0, "rel": _rel, "entry": _entry}
    if not _entry.get("ok"):
        _st["error"] = str(_entry.get("error") or "source_unavailable")
        ctx["_m49485_funnel"] = _st
        return _st
    _text = str(_entry.get("text") or "")
    _rows: list = []
    _perr = 0
    for _ln in _text.splitlines():
        _s = _ln.strip()
        if not _s:
            continue
        try:
            _row = _m49485_json.loads(_s)
        except ValueError as _e:
            _m49485_warn(ctx, "funnel_bad_line:%s" % _m49485_note_exc(_e))
            _perr += 1
            continue
        if not isinstance(_row, dict):
            _perr += 1
            continue
        _at = _m49485_to_ts(_row.get("at"))
        if _at is None:
            _perr += 1
            continue
        _rows.append({"at": _at, "row": _row})
    _st["ok"] = True
    _st["rows"] = _rows
    _st["parse_errors"] = _perr
    _st["max_at"] = max([_r["at"] for _r in _rows]) if _rows else None
    _m49485_set_ref_ts(_entry, _st["max_at"])
    ctx["_m49485_funnel"] = _st
    return _st


_M49485_FUNNEL_FIELDS = ("candidate", "admitted", "processed",
                         "submitted", "submitted_to_approval",
                         "llm_attempted", "llm_verified", "repaired")


def _m49485_funnel_fact(ctx: dict, key: str, window_s: float) -> dict:
    _st = _m49485_funnel_state(ctx)
    _rel = _st.get("rel") or _M49485_REL["funnel"]
    if not _st["ok"]:
        return _m49485_unknown_fact(
            ctx, key, source="repair_funnel", source_path=_rel,
            error=_st["error"] or "funnel_unavailable")
    _now = float(ctx["now"])
    _lo = _now - float(window_s)
    _rows = [_r for _r in _st["rows"] if _lo <= _r["at"] <= _now]
    _rows_n = len(_rows)
    _sums = {k: 0 for k in _M49485_FUNNEL_FIELDS}
    for _r in _rows:
        _row = _r["row"]
        for _f in _M49485_FUNNEL_FIELDS:
            _v = _row.get(_f)
            if isinstance(_v, bool) or not isinstance(_v, (int, float)):
                continue
            if math.isfinite(float(_v)):
                _sums[_f] += int(_v)
    _value = {"rounds": int(_rows_n)}
    for _f in _M49485_FUNNEL_FIELDS:
        _value[_f] = int(_sums[_f])
    _value["parse_errors"] = int(_st["parse_errors"])
    _cav = ["llm_attempted 是尝试数不是成功数；submitted≠repaired；llm_verified 依赖 TestGenerator/subproc，外审 P1-01/EXT-02-04 未修前不可当 confirmed 修复成功",
            "rounds=窗口内有效行数（生产行无 rounds 字段，不按字段求和）",
            "窗口按 at 落入 [now-%d, now] 求和；parse_errors=%d" % (
                int(window_s), int(_st["parse_errors"]))]
    _ts = max([_r["at"] for _r in _rows]) if _rows else _st["max_at"]
    return _m49485_make_fact(
        ctx, value=_value, unit=None, source="repair_funnel",
        source_path=_rel, source_ts=_ts,
        denominator="rows=%d" % int(_rows_n), coverage=None,
        caveats=_cav, evidence_ref="repair_funnel.jsonl", status="derived",
        confidence="medium", error=None)


def _m49485_funnel_24h(ctx: dict) -> dict:
    return _m49485_funnel_fact(ctx, "repair_funnel.24h", 86400.0)


def _m49485_funnel_7d(ctx: dict) -> dict:
    return _m49485_funnel_fact(ctx, "repair_funnel.7d", 604800.0)


def _m49485_code_learning_fact(ctx: dict) -> dict:
    _hs = _m49485_health_state(ctx)
    _rel = _M49485_REL["health"]
    if _hs["data"] is None:
        return _m49485_unknown_fact(
            ctx, "learning.code_learning", source="health_snapshot",
            source_path=_rel, error=_hs["error"] or "health_unavailable",
            source_ts=_hs["ts"])
    _subs = _hs["data"].get("subsystems")
    _cp = _subs.get("code_progress") if isinstance(_subs, dict) else None
    if not isinstance(_cp, dict):
        return _m49485_unknown_fact(
            ctx, "learning.code_learning", source="health_snapshot",
            source_path=_rel, error="code_progress_missing",
            source_ts=_hs["ts"])
    _fields = ("state", "understood", "total_methods", "mastery_pct",
               "age_sec", "source", "reason")
    _miss = [k for k in _fields if k not in _cp]
    if _miss:
        return _m49485_unknown_fact(
            ctx, "learning.code_learning", source="health_snapshot",
            source_path=_rel, error="missing_fields:" + ",".join(_miss),
            source_ts=_hs["ts"])
    _value = {k: _cp.get(k) for k in _fields}
    _u = _cp.get("understood")
    _t = _cp.get("total_methods")
    _coverage = None
    if (isinstance(_u, (int, float)) and not isinstance(_u, bool)
            and isinstance(_t, (int, float)) and not isinstance(_t, bool)
            and float(_t) > 0):
        _r = float(_u) / float(_t)
        _coverage = _r if 0.0 <= _r <= 1.0 else None
    _cav = ["来自健康快照 subsystems.code_progress；understood/total_methods 不等于已学会全部"]
    _args = _m49485_health_fact_args(_hs, _cav)
    return _m49485_make_fact(
        ctx, value=_value, unit=None, source="health_snapshot",
        source_path=_rel, source_ts=_hs["ts"],
        denominator="total_methods=%s" % _t, coverage=_coverage,
        evidence_ref="health_snapshot.subsystems.code_progress",
        error=None, **_args)


def _m49485_verify_feedback_fact(ctx: dict) -> dict:
    _rel = _M49485_REL["verify_feedback"]
    _entry = _m49485_read_source(ctx, "verify_feedback_ledger", _rel, "json")
    if not _entry.get("ok"):
        return _m49485_unknown_fact(
            ctx, "learning.verify_feedback", source="verify_feedback_ledger",
            source_path=_rel, error=str(_entry.get("error") or "source_unavailable"))
    _obj, _err = _m49485_load_json(ctx, _entry)
    if _err:
        return _m49485_unknown_fact(
            ctx, "learning.verify_feedback", source="verify_feedback_ledger",
            source_path=_rel, error=_err)
    if not isinstance(_obj, dict):
        return _m49485_unknown_fact(
            ctx, "learning.verify_feedback", source="verify_feedback_ledger",
            source_path=_rel, error="bad_json_type:%s" % type(_obj).__name__)
    _applied = _obj.get("applied")
    if not isinstance(_applied, dict):
        return _m49485_unknown_fact(
            ctx, "learning.verify_feedback", source="verify_feedback_ledger",
            source_path=_rel, error="applied_missing")
    _pt = 0
    _pf = 0
    _pn = 0
    _last_at: float | None = None
    for _v in _applied.values():
        if not isinstance(_v, dict):
            _pn += 1
            continue
        _p = _v.get("passed")
        if _p is True:
            _pt += 1
        elif _p is False:
            _pf += 1
        else:
            _pn += 1
        _at = _m49485_to_ts(_v.get("at"))
        if _at is not None and (_last_at is None or _at > _last_at):
            _last_at = _at
    _value = {"applied_total": len(_applied), "passed_true": _pt,
              "passed_false": _pf, "passed_none": _pn,
              "last_at": _last_at, "unmapped": None, "ambiguous": None,
              "written": None}
    _m49485_set_ref_ts(_entry, _last_at)
    _cav = ["仅 applied 状态翻转台账；unmapped/ambiguous/written 无字段保持 null，不得当 0；外审 LOG-03-01 未修前不得宣称反馈失败/效率"]
    return _m49485_make_fact(
        ctx, value=_value, unit=None, source="verify_feedback_ledger",
        source_path=_rel, source_ts=_last_at,
        denominator="applied_total=%d" % len(_applied), coverage=None,
        caveats=_cav, evidence_ref="verify_feedback.applied",
        status="downgraded", confidence="low", error=None)


def _m49485_identity_session_fact(ctx: dict) -> dict:
    _base = "消息级会话作用域；is_test=true 只代表本会话，不写全局、不代表真实用户"
    _sctx = ctx.get("session_ctx")
    if not isinstance(_sctx, dict):
        return _m49485_unknown_fact(
            ctx, "identity.session", source="session_ctx",
            error="session_ctx_not_dict", caveats=[_base])
    _miss: list = []
    _un = _sctx.get("user_name")
    if not (isinstance(_un, str) and _un.strip()):
        _miss.append("user_name")
    _sid = _sctx.get("session_id")
    if not (isinstance(_sid, str) and _sid.strip()):
        _miss.append("session_id")
    _it = _sctx.get("is_test")
    if not isinstance(_it, bool):
        _miss.append("is_test")
    if _miss:
        return _m49485_unknown_fact(
            ctx, "identity.session", source="session_ctx",
            error="missing_fields:" + ",".join(_miss), caveats=[_base])
    _actor = _sctx.get("actor_role")
    if not isinstance(_actor, str):
        _actor = None
    _isrc = _sctx.get("identity_source")
    if not isinstance(_isrc, str):
        _isrc = None
    _value = {"user_name": _un, "actor_role": _actor, "session_id": _sid,
              "is_test": _it, "identity_source": _isrc}
    return _m49485_make_fact(
        ctx, value=_value, unit=None, status="confirmed", confidence="high",
        source="session_ctx", source_path="", source_ts=None,
        denominator=None, coverage=None, caveats=[_base],
        evidence_ref=None, error=None)


def _m49485_identity_presence_global(ctx: dict) -> dict:
    _hs = _m49485_health_state(ctx)
    _rel = _M49485_REL["health"]
    if _hs["data"] is None:
        return _m49485_unknown_fact(
            ctx, "identity.presence_global", source="health_snapshot",
            source_path=_rel, error=_hs["error"] or "health_unavailable",
            source_ts=_hs["ts"])
    _cu = _hs["data"].get("current_user")
    if not (isinstance(_cu, str) and _cu.strip()):
        return _m49485_unknown_fact(
            ctx, "identity.presence_global", source="health_snapshot",
            source_path=_rel, error="current_user_missing",
            source_ts=_hs["ts"])
    _cav = ["全局 current_user 可能被测试轮/历史状态污染，不得当当前用户身份；仅调试参考（493.483 隔离开关默认关）"]
    return _m49485_make_fact(
        ctx, value=str(_cu), unit=None, status="downgraded",
        confidence="low", source="health_snapshot", source_path=_rel,
        source_ts=_hs["ts"], denominator=None, coverage=None,
        caveats=_cav, evidence_ref="health_snapshot.current_user",
        error=None)


def _m49485_session_scope_fact(ctx: dict) -> dict:
    _base = "仅当前会话作用域，不含长期身份；不读 personas.json"
    _sctx = ctx.get("session_ctx")
    if not isinstance(_sctx, dict):
        return _m49485_unknown_fact(
            ctx, "session.scope", source="session_ctx",
            error="session_ctx_not_dict", caveats=[_base])
    _miss: list = []
    _sid = _sctx.get("session_id")
    if not (isinstance(_sid, str) and _sid.strip()):
        _miss.append("session_id")
    _it = _sctx.get("is_test")
    if not isinstance(_it, bool):
        _miss.append("is_test")
    if _miss:
        return _m49485_unknown_fact(
            ctx, "session.scope", source="session_ctx",
            error="missing_fields:" + ",".join(_miss), caveats=[_base])
    _actor = _sctx.get("actor_role")
    if not isinstance(_actor, str):
        _actor = None
    _value = {"session_id": _sid, "is_test": _it, "actor_role": _actor}
    return _m49485_make_fact(
        ctx, value=_value, unit=None, status="confirmed", confidence="high",
        source="session_ctx", source_path="", source_ts=None,
        denominator=None, coverage=None, caveats=[_base],
        evidence_ref=None, error=None)


_M49485_PROVIDERS = {
    "health.overall": _m49485_health_overall,
    "health.weakest_dimension": _m49485_health_weakest,
    "health.issues_count": _m49485_health_issues,
    "scan.raw.total": _m49485_scan_total,
    "scan.raw.high": _m49485_scan_high,
    "scan.raw.medium": _m49485_scan_medium,
    "scan.raw.low": _m49485_scan_low,
    "problem_pool.total": _m49485_audit_total,
    "problem_pool.by_status": _m49485_pool_by_status,
    "problem_pool.verified": _m49485_pool_verified,
    "problem_pool.fixed": _m49485_pool_fixed,
    "problem_pool.claimed": _m49485_pool_claimed,
    "problem_pool.evidence_coverage": _m49485_pool_ev_coverage,
    "self_check.confirmed_defects": _m49485_self_check_confirmed,
    "quality.historical": _m49485_quality_fact,
    "patch_queue.total": _m49485_pending_total,
    "patch_queue.pending": _m49485_pending_pending,
    "patch_queue.pending_high": _m49485_pending_pending_high,
    "patch_queue.verified": _m49485_pending_verified,
    "patch_queue.approved": _m49485_pending_approved,
    "patch_queue.invalid_approved": _m49485_pending_invalid_approved,
    "repair_funnel.24h": _m49485_funnel_24h,
    "repair_funnel.7d": _m49485_funnel_7d,
    "learning.code_learning": _m49485_code_learning_fact,
    "learning.verify_feedback": _m49485_verify_feedback_fact,
    "identity.session": _m49485_identity_session_fact,
    "identity.presence_global": _m49485_identity_presence_global,
    "session.scope": _m49485_session_scope_fact,
}


def _m49485_safe_provider(ctx: dict, key: str) -> dict:
    _fn = _M49485_PROVIDERS.get(key)
    if not callable(_fn):
        return _m49485_unknown_fact(
            ctx, key, error="unknown_fact_key", caveats=["未定义的事实键"])
    try:
        return _fn(ctx)
    except Exception as _e:
        _m49485_warn(ctx, "provider_error:%s:%s" % (key, _m49485_note_exc(_e)))
        _err = _m49485_note_exc(_e)
        return _m49485_unknown_fact(
            ctx, key, error="provider_error:" + _err,
            caveats=["provider 异常已收敛为 unknown"])


def _m49485_normalize_keys(keys: Any) -> list:
    if keys is None:
        return list(_M49485_FACT_KEYS)
    if isinstance(keys, (list, tuple)):
        _raw = list(keys)
    else:
        _raw = [keys]
    _out: list = []
    _seen: set = set()
    for _k in _raw:
        _ks = str(_k)
        if _ks not in _seen:
            _seen.add(_ks)
            _out.append(_ks)
    return _out


def _m49485_fallback_snapshot(keys: Any, now: float, error: str) -> dict:
    _gen = _m49485_iso(now)
    _req = _m49485_normalize_keys(keys)
    _ctx = {"root": "", "root_real": "", "now": now, "generated_at": _gen,
            "ttl_s": 30.0, "session_ctx": None, "read_cache": {},
            "sources": [], "warnings": ["snapshot_build_failed"], "listed": {}}
    _facts: dict = {}
    for _k in _req:
        _facts[_k] = _m49485_unknown_fact(
            _ctx, _k, error="snapshot_build_failed:" + str(error or "error"),
            caveats=["快照构建异常已收敛为 unknown"])
    _missing = sorted([_k for _k, _v in _facts.items()
                       if _v.get("status") == "unknown"])
    return {"schema_version": _M49485_SCHEMA_VERSION,
            "generated_at": _gen, "as_of": _gen, "proc_gen": "",
            "startup_head": "unknown", "sources": [], "facts": _facts,
            "missing": _missing, "warnings": ["snapshot_build_failed"]}


def _m49485_build_impl(root: Any, session_ctx: Any, keys: Any,
                       ttl_s: Any, now: float) -> dict:
    if root is None or str(root).strip() == "":
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
    else:
        _root = os.path.abspath(str(root))
    _root_real = os.path.realpath(_root)
    _gen = _m49485_iso(now)
    try:
        _ttl = float(ttl_s if ttl_s is not None else 30)
    except (TypeError, ValueError, OverflowError) as _e:
        _m49485_note_exc(_e)
        _ttl = 30.0
    _ctx: dict = {"root": _root, "root_real": _root_real, "now": float(now),
                  "generated_at": _gen, "ttl_s": _ttl,
                  "session_ctx": session_ctx, "read_cache": {},
                  "sources": [], "warnings": [], "listed": {}}
    _req = list(_M49485_FACT_KEYS) if keys is None else _m49485_normalize_keys(keys)
    _facts: dict = {}
    for _k in _req:
        _facts[_k] = _m49485_safe_provider(_ctx, _k)
    _proc_gen = ""
    if any(_M49485_KEY_SOURCE.get(_k) == "health" for _k in _req):
        _hs = _ctx.get("_m49485_health")
        if isinstance(_hs, dict) and isinstance(_hs.get("data"), dict):
            _proc_gen = str(_hs["data"].get("proc_gen") or "")
    _startup = _m49485_startup_head()
    _ts_vals: list = []
    for _r in _ctx["sources"]:
        _st = _r.get("source_ts")
        if isinstance(_st, (int, float)) and not isinstance(_st, bool):
            try:
                _f = float(_st)
            except (TypeError, ValueError, OverflowError) as _e:
                _m49485_note_exc(_e)
                continue
            if math.isfinite(_f):
                _ts_vals.append(_f)
    _as_of = _m49485_iso(max(_ts_vals)) if _ts_vals else _gen
    _missing = sorted([_k for _k, _v in _facts.items()
                       if _v.get("status") == "unknown"])
    return {"schema_version": _M49485_SCHEMA_VERSION,
            "generated_at": _gen, "as_of": _as_of, "proc_gen": _proc_gen,
            "startup_head": _startup, "sources": _ctx["sources"],
            "facts": _facts, "missing": _missing,
            "warnings": list(_ctx["warnings"])}


def build_self_report_snapshot(root: str | None = None, *,
                               session_ctx: dict | None = None,
                               keys: list[str] | tuple[str, ...] | None = None,
                               ttl_s: float = 30,
                               now: float | None = None) -> dict:
    """★493.485 只读事实层核心：固定来源只读快照；不写盘、不抛异常。"""
    try:
        _now = float(now if now is not None else time.time())
        return _m49485_build_impl(root, session_ctx, keys, ttl_s, _now)
    except Exception as _e:
        _m49485_note_exc(_e)
        _err = _m49485_note_exc(_e)
        try:
            _now2 = float(now if now is not None else time.time())
        except (TypeError, ValueError, OverflowError) as _e2:
            _m49485_note_exc(_e2)
            _now2 = time.time()
        return _m49485_fallback_snapshot(keys, _now2, _err)


def _m49485_disabled_snapshot(*, keys: Any = None, now: float | None = None,
                              **kwargs: Any) -> dict:
    _now = float(now if now is not None else time.time())
    _gen = _m49485_iso(_now)
    if keys is None:
        _miss: list = []
    elif isinstance(keys, (list, tuple)):
        _miss = [str(_k) for _k in keys]
    else:
        _miss = [str(keys)]
    return {"schema_version": _M49485_SCHEMA_VERSION,
            "generated_at": _gen, "as_of": _gen, "proc_gen": "",
            "startup_head": _m49485_startup_head(), "sources": [],
            "facts": {}, "missing": _miss,
            "warnings": ["self_report_bus_disabled"]}


def _m49485_disabled_fact(key: str, now: float | None = None) -> dict:
    _now = float(now if now is not None else time.time())
    _ctx = {"generated_at": _m49485_iso(_now), "now": _now}
    return _m49485_make_fact(
        _ctx, value=None, unit=None, status="unknown", confidence="none",
        source="", source_path="", source_ts=None, denominator=None,
        coverage=None, caveats=["self_report_bus_disabled"],
        evidence_ref=None, error="disabled")


class SelfReportBus:
    """★493.485 自述总线只读事实层入口（开关 M49485_SELF_REPORT_BUS 默认关）。"""

    def snapshot(self, *, session_ctx: dict | None = None, keys: Any = None,
                 ttl_s: float = 30, root: str | None = None,
                 now: float | None = None) -> dict:
        if not _m49485_flag_on():
            return _m49485_disabled_snapshot(keys=keys, now=now)
        return build_self_report_snapshot(
            root=root, session_ctx=session_ctx, keys=keys,
            ttl_s=ttl_s, now=now)

    def get_fact(self, key: str, *, session_ctx: dict | None = None,
                 root: str | None = None, now: float | None = None) -> dict:
        _key = str(key)
        if not _m49485_flag_on():
            return _m49485_disabled_fact(_key, now=now)
        _snap = self.snapshot(session_ctx=session_ctx, keys=[_key],
                              root=root, now=now)
        _facts = _snap.get("facts") if isinstance(_snap, dict) else None
        if isinstance(_facts, dict) and isinstance(_facts.get(_key), dict):
            return _facts[_key]
        _now = float(now if now is not None else time.time())
        return _m49485_unknown_fact(
            {"generated_at": _m49485_iso(_now)},
            _key, error="unknown_fact_key", caveats=["未定义的事实键"])

    # ==================== ★493.486 A203-P0 自述总线二：对话路由与诚实表达 ====================
    def answer(self, question: str, *, session_ctx: dict | None = None,
               root: str | None = None, now: float | None = None,
               ttl_s: float = 30) -> dict:
        """确定性自述问答：按类别只读所需事实并诚实渲染（零 LLM/零写盘/零网络）。"""
        try:
            _m49486_now = float(now if now is not None else time.time())
            _m49486_route = _m49486_route_on()
            if not _m49486_route:
                return _m49486_answer_obj(
                    "disabled", None, "", {}, [], ["self_report_route_disabled"],
                    [], "")
            _m49486_bus = _m49485_flag_on()
            if not _m49486_bus:
                return _m49486_answer_obj(
                    "unknown", None,
                    "自述总线未启用，当前读不到（M49485_SELF_REPORT_BUS=False）。",
                    {}, [], ["self_report_bus_disabled"], [], "")
            _m49486_cat = classify_self_report_question(str(question or ""))
            if _m49486_cat is None:
                return _m49486_answer_obj(
                    "out_of_scope", None, "", {}, [],
                    ["not_self_report_question"], [], "")
            _m49486_keys = list(_M49486_CATEGORY_KEYS.get(_m49486_cat) or ())
            _m49486_snap = build_self_report_snapshot(
                root=root, session_ctx=session_ctx, keys=_m49486_keys,
                ttl_s=ttl_s, now=_m49486_now)
            _m49486_facts = (_m49486_snap.get("facts")
                             if isinstance(_m49486_snap, dict) else {})
            if not isinstance(_m49486_facts, dict):
                _m49486_facts = {}
            _m49486_missing = (_m49486_snap.get("missing")
                               if isinstance(_m49486_snap, dict) else [])
            if not isinstance(_m49486_missing, list):
                _m49486_missing = []
            _m49486_warnings = (_m49486_snap.get("warnings")
                                if isinstance(_m49486_snap, dict) else [])
            _m49486_warnings = list(_m49486_warnings) if isinstance(
                _m49486_warnings, list) else []
            _m49486_ans, _m49486_xwarn, _m49486_xrefs = _m49486_render_answer(
                _m49486_cat, str(question or ""), _m49486_facts,
                _m49486_snap if isinstance(_m49486_snap, dict) else {},
                _m49486_missing, _m49486_now)
            _m49486_warnings = _m49486_merge_list(
                _m49486_warnings, _m49486_xwarn)
            _m49486_refs: list = []
            for _m49486_r in (_m49486_xrefs or []):
                _m49486_rs = str(_m49486_r or "").strip()
                if _m49486_rs and _m49486_rs not in _m49486_refs:
                    _m49486_refs.append(_m49486_rs)
                if len(_m49486_refs) >= 5:
                    break
            for _m49486_f in _m49486_facts.values():
                if not isinstance(_m49486_f, dict):
                    continue
                _m49486_ev = _m49486_f.get("evidence_ref")
                if isinstance(_m49486_ev, str) and _m49486_ev.strip():
                    if _m49486_ev.strip() not in _m49486_refs:
                        _m49486_refs.append(_m49486_ev.strip())
                    if len(_m49486_refs) >= 5:
                        break
            _m49486_refs = _m49486_refs[:5]
            _m49486_as_of = (_m49486_snap.get("as_of")
                             if isinstance(_m49486_snap, dict) else "") or ""
            _m49486_ans = str(_m49486_ans or "")[:_M49486_ANSWER_MAX]
            return _m49486_answer_obj(
                "self_report", _m49486_cat, _m49486_ans, _m49486_facts,
                sorted(_m49486_missing), _m49486_warnings, _m49486_refs,
                str(_m49486_as_of))
        except Exception as _m49486_e:
            _m49485_note_exc(_m49486_e)
            return _m49486_answer_obj(
                "unknown", None, "自述总线读取异常，当前读不到，不能判断。",
                {}, [], ["self_report_answer_error"], [], "")


_M49486_ANSWER_MAX = 1600
_M49486_CATEGORY_KEYS = {
    "problem_overview": (
        "health.overall", "health.weakest_dimension",
        "scan.raw.total", "scan.raw.high", "scan.raw.medium", "scan.raw.low",
        "problem_pool.total", "problem_pool.by_status",
        "problem_pool.verified", "problem_pool.fixed", "problem_pool.claimed",
        "problem_pool.evidence_coverage", "self_check.confirmed_defects"),
    "self_review": (
        "patch_queue.total", "patch_queue.pending", "patch_queue.pending_high",
        "patch_queue.verified", "patch_queue.approved",
        "repair_funnel.24h", "repair_funnel.7d"),
    "root_cause": (
        "health.overall", "scan.raw.total", "problem_pool.total",
        "problem_pool.by_status", "problem_pool.verified",
        "problem_pool.fixed", "problem_pool.claimed",
        "self_check.confirmed_defects"),
    "scan_claim": (
        "scan.raw.total", "scan.raw.high", "scan.raw.medium", "scan.raw.low",
        "problem_pool.total", "problem_pool.verified",
        "problem_pool.fixed", "problem_pool.claimed",
        "self_check.confirmed_defects", "problem_pool.evidence_coverage"),
    "optimization_status": (
        "patch_queue.total", "patch_queue.pending", "patch_queue.pending_high",
        "patch_queue.verified", "patch_queue.approved",
        "patch_queue.invalid_approved", "repair_funnel.24h",
        "repair_funnel.7d", "learning.code_learning"),
    "learning_status": (
        "learning.code_learning", "learning.verify_feedback"),
    "search_quality": (),
    "external_claim": (
        "patch_queue.verified", "learning.verify_feedback",
        "identity.presence_global"),
}


def _m49486_route_on() -> bool:
    try:
        import config as _m49486_cfg
        return bool(getattr(_m49486_cfg, "M49486_SELF_REPORT_ROUTE", False))
    except Exception as _m49486_e:
        _m49485_note_exc(_m49486_e)
        return False


def _m49486_answer_obj(route: str, category: str | None, answer: str,
                       facts: dict, missing: list, warnings: list,
                       evidence_refs: list, as_of: str) -> dict:
    return {
        "route": str(route),
        "category": category,
        "answer": str(answer or ""),
        "facts": facts if isinstance(facts, dict) else {},
        "missing": list(missing or []),
        "warnings": list(warnings or []),
        "evidence_refs": list(evidence_refs or []),
        "as_of": str(as_of or ""),
    }


def _m49486_merge_list(a: list, b: list) -> list:
    _out: list = []
    for _x in list(a or []) + list(b or []):
        _s = str(_x)
        if _s and _s not in _out:
            _out.append(_s)
    return _out


def _m49486_norm_q(question: Any) -> str:
    return re.sub(r"\s+", " ", str(question or "").strip())


def _m49486_external_kinds(question: Any) -> list:
    _q = _m49486_norm_q(question)
    _low = _q.lower()
    _kinds: list = []
    if (any(_w in _q for _w in ("回读", "回写结果", "回读结果", "动作回读"))
            or "readback" in _low
            or ("稳定" in _q and any(_w in _q for _w in ("动作", "回读", "结果", "timeout")))):
        _kinds.append("readback")
    if (any(_w in _low for _w in ("mark_consumed", "report_bus", "消费持久化",
                                  "持久消费", "消费状态", "消费率", "报告总线"))
            or ("消费" in _q and any(_w in _q for _w in ("持久", "落盘", "持久化")))):
        _kinds.append("consumption")
    if (any(_w in _low for _w in ("testgenerator", "测试通过", "测试已通过"))
            or ("测试" in _q and "通过" in _q)
            or ("测试结果" in _q and any(_w in _q for _w in ("你", "自审", "补丁",
                                                             "可信", "验证")))):
        _kinds.append("test_result")
    if (any(_w in _low for _w in ("空补丁", "empty_patch", "parsed=0", "parsed = 0"))
            or "空 patch" in _low):
        _kinds.append("empty_patch")
    if not _kinds and ("外审" in _q and any(_w in _q for _w in ("风险", "字段", "降级",
                                                               "可信"))):
        _kinds = ["readback", "consumption", "test_result", "empty_patch"]
    return _kinds


def _m49486_is_scan_claim(question: Any) -> bool:
    _q = _m49486_norm_q(question)
    if not _q:
        return False
    _self_ref = any(_w in _q for _w in ("你", "大脑皮层", "皮层", "控制器"))
    _scan_src = any(_w in _q for _w in ("大脑皮层", "皮层", "扫描器", "扫描",
                                        "审出", "扫出", "检出"))
    if not (_self_ref and _scan_src):
        return False
    _has_problem = any(_w in _q for _w in ("问题", "个", "严重", "高", "中", "低"))
    if not _has_problem:
        return False
    _has_digits = bool(re.search(r"\d", _q))
    _has_advice = any(_w in _q for _w in ("修复建议", "建议", "怎么修", "怎么办",
                                          "如何修", "修复", "处理"))
    _has_explicit_scanner = any(_w in _q for _w in ("大脑皮层", "皮层", "扫描器",
                                                    "审出", "扫出"))
    if _has_digits and _has_advice:
        return True
    if _has_digits and _has_explicit_scanner:
        return True
    if _has_advice and _has_explicit_scanner:
        return True
    return False


def _m49486_has_external_target(question: Any) -> bool:
    """普通代码/文档/外部对象指代（用于自述分类器不劫持普通问答）。"""
    _q = _m49486_norm_q(question)
    return any(_w in _q for _w in (
        "这段", "这份", "这个函数", "这个搜索", "搜索框", "搜索算法", "前端",
        "代码", "函数", "合同", "文档", "方案", "算法", "脚本", "程序",
        "bug", "报错", "项目文件"))


def classify_self_report_question(question: str) -> str | None:
    """确定性问句分类（纯函数、零 IO、零 LLM）；非自述总线问句返回 None。

    ★493.486 补正：按「自述对象/系统自身 + 自述意图」双条件命中；
    普通代码/函数/合同/方案/搜索算法/搜索框/日志排障等外部对象问答一律 None。
    """
    _q = _m49486_norm_q(question)
    if not _q:
        return None
    _low = _q.lower()
    # R4/R5 以及身份/视觉边界绝不劫持
    if any(_w in _q for _w in ("我是谁", "你是谁", "我叫什么", "我是什么人",
                               "你叫什么", "眼睛", "看到什么", "看见什么",
                               "视觉", "摄像头", "画面", "长什么样")):
        return None
    # 闲聊/天气/普通常识不劫持
    if any(_w in _q for _w in ("天气怎样", "今天天气", "下雨", "气温", "菜谱",
                               "怎么做菜", "股票")):
        return None
    _ext_target = _m49486_has_external_target(_q)
    if _m49486_external_kinds(_q):
        return "external_claim"
    if _m49486_is_scan_claim(_q):
        return "scan_claim"
    if (any(_w in _q for _w in ("优化逻辑", "优化流程", "优化系统", "你的优化"))
            and any(_w in _q for _w in ("停摆", "停了", "停住", "卡住", "不动",
                                        "停了吗", "是否停", "停滞"))):
        return "optimization_status"
    # R8：必须明确是在问“你/系统的学习进展/学过什么”，不劫持“帮我学习/教我学习”
    _r8_verb = any(_w in _q for _w in (
        "你有没有学习", "你有没有学过", "你是否学过", "你学过", "你学了",
        "你学到", "你学习了", "你掌握", "你最近学", "你的学习", "你自己学习",
        "学习进展", "学习状态"))
    _r8_domain = any(_w in _q for _w in (
        "网络安全", "脉冲架构", "架构知识", "安全知识", "知识", "进展", "状态"))
    _r8_ask_help = any(_w in _q for _w in ("帮我", "教我", "怎么学习", "如何学习",
                                           "我想学", "我要学"))
    if _r8_verb and _r8_domain and not _r8_ask_help:
        return "learning_status"
    # R9：必须指向“系统自身搜索/控制器检索质量/你能否自己加强搜索能力”
    if (("搜索" in _q or "检索" in _q)
            and any(_w in _q for _w in ("质量", "加强", "优化", "成功率", "提高",
                                        "不高", "不好", "差", "能力", "怎么样",
                                        "提升", "能否"))):
        _r9_self = (
            ("控制器" in _q and ("搜索" in _q or "检索" in _q))
            or any(_w in _q for _w in (
                "你的搜索", "你的检索", "搜索能力", "检索能力",
                "你自己", "自己加强", "自己提升", "能否自己加强",
                "能否自己提升", "自己优化搜索", "自己优化检索"))
            or ("自己" in _q and any(_w in _q for _w in ("加强", "提升", "优化"))
                and any(_w in _q for _w in ("搜索", "检索")))
        )
        if _r9_self and not _ext_target:
            return "search_quality"
    # R2：必须指向自身/系统逻辑闭环审查，不劫持“审查这段代码/合同”
    _r2_verb = any(_w in _q for _w in (
        "自己审查", "自我审查", "自审", "审查自己", "检查自己", "全面审查",
        "全部逻辑闭环"))
    _r2_scope = (
        any(_w in _q for _w in ("逻辑闭环", "闭环", "全部", "整体", "系统",
                                "自身", "自身运行", "运行机制", "自我"))
        or ("你自己" in _q and "自己" in _q.replace("你自己", "", 1))
    )
    _r2_obj = any(_w in _q for _w in ("问题", "修复", "建议", "审查", "分析",
                                      "闭环", "逻辑"))
    if _r2_verb and _r2_scope and _r2_obj and not _ext_target:
        return "self_review"
    # R3：根因必须带系统/运行语境（运行日志/运行中/系统运行/系统日志）
    _r3_root = any(_w in _q for _w in ("根因", "根本原因", "根因分析"))
    _r3_run = (
        any(_w in _q for _w in ("运行日志", "运行中", "运行过程", "线上",
                                "系统运行", "运行期"))
        or ("系统" in _q and "日志" in _q)
    )
    if _r3_root and _r3_run:
        return "root_cause"
    # R1：必须明确指代曈曈自身（你自己/你自身/自我/你的问题状态等）+ 问题/状态，
    #     且不是对代码/函数/合同等外部对象的提问
    _r1_self = (
        any(_w in _q for _w in ("你自己", "你自身", "你身上", "自我问题",
                                "你的问题", "你的状态", "你的毛病", "你的缺陷",
                                "你有什么问题", "你哪里有问题", "你个人状态"))
        or ("你感觉" in _q and "自己" in _q)
        or ("你觉得" in _q and "自己" in _q)
        or ("你感觉自身" in _q)
    )
    _r1_obj = any(_w in _q for _w in ("问题", "状态", "毛病", "缺陷", "哪里"))
    if _r1_self and _r1_obj and not _ext_target:
        return "problem_overview"
    if "自我问题" in _q and any(_w in _q for _w in ("有哪些", "是什么", "有哪些问题")) \
            and not _ext_target:
        return "problem_overview"
    return None

def session_ctx_from_payload(payload: dict, *, message_user: str = "") -> dict:
    """从消息级 payload 构造会话上下文；不读全局 current_user/personas.json。"""
    _p = payload if isinstance(payload, dict) else {}
    _is_test = _p.get("is_test") is True
    _un = _p.get("user_name")
    if not (isinstance(_un, str) and _un.strip()):
        _un = message_user if isinstance(message_user, str) else ""
    _actor = _p.get("actor_role")
    _actor = _actor if isinstance(_actor, str) and _actor.strip() else "owner"
    _sid = _p.get("session_id")
    if not (isinstance(_sid, str) and _sid.strip()):
        _sid = "test" if _is_test else "console"
    _src = _p.get("source")
    if not (isinstance(_src, str) and _src.strip()):
        _src = "test" if _is_test else "console"
    return {"user_name": _un, "actor_role": _actor, "session_id": _sid,
            "is_test": _is_test, "identity_source": _src}


_M49486_DOWNGRADE_RULES = {
    "readback": {
        "status": "downgraded",
        "reason": "readback_unverified",
        "forbidden_phrases": ["已稳定", "已确认稳定", "回读已验证", "timeout_enforced=true"],
        "description": "动作回读结果未证实（timeout_enforced=false），readback_unverified；不能作为可靠依据，仅降级展示。",
    },
    "consumption": {
        "status": "downgraded",
        "reason": "memory_only",
        "forbidden_phrases": ["已持久消费", "已持久化", "persisted=true"],
        "description": "报告总线消费状态仅内存记录（persisted=false），memory_only；不能当作持久化依据。",
    },
    "test_result": {
        "status": "unknown",
        "reason": "not_run",
        "forbidden_phrases": ["测试通过", "已通过", "测试已通过"],
        "description": "TestGenerator 结果异常/不可用标 not_run，不计入确认；需独立复跑，不能当作确定结果。",
    },
    "empty_patch": {
        "status": "unknown",
        "reason": "empty_patch_no_ast",
        "forbidden_phrases": ["空补丁通过", "已验证", "parsed>0"],
        "description": "空补丁 parsed=0 标 empty_patch_no_ast / not_verified，不计入确认；需重新解析与独立核验。",
    },
}
_M49486_DOWNGRADE_ALIAS = {
    "action_readback": "readback",
    "readback_unverified": "readback",
    "readback": "readback",
    "report_bus": "consumption",
    "consumption": "consumption",
    "memory_only": "consumption",
    "test": "test_result",
    "test_generator": "test_result",
    "testgenerator": "test_result",
    "test_result": "test_result",
    "not_run": "test_result",
    "empty_patch": "empty_patch",
    "empty_patch_no_ast": "empty_patch",
    "empty_patch_ast": "empty_patch",
}


def downgrade_external_claim(kind: str) -> dict:
    """外审风险字段固定降级规则（纯函数、零 IO；绝不返回 confirmed）。"""
    _k = str(kind or "").strip().lower()
    _canon = _M49486_DOWNGRADE_ALIAS.get(_k, _k)
    _rule = _M49486_DOWNGRADE_RULES.get(_canon)
    if not isinstance(_rule, dict):
        return {
            "status": "unknown",
            "reason": "unknown_external_claim_kind",
            "forbidden_phrases": ["confirmed", "已稳定", "已持久化", "测试通过", "已验证"],
            "description": "未知外审字段类型，保持 unknown，不当作 confirmed。",
        }
    return {
        "status": str(_rule["status"]),
        "reason": str(_rule["reason"]),
        "forbidden_phrases": list(_rule["forbidden_phrases"]),
        "description": str(_rule["description"]),
    }


def _m49486_fact_status(f: Any) -> str:
    if not isinstance(f, dict):
        return "unknown/none"
    return "%s/%s" % (str(f.get("status") or "unknown"),
                      str(f.get("confidence") or "none"))


def _m49486_is_unknown(f: Any) -> bool:
    return (not isinstance(f, dict) or f.get("status") == "unknown"
            or f.get("value") is None)


def _m49486_fact_val(f: Any) -> str:
    if _m49486_is_unknown(f):
        _err = f.get("error") if isinstance(f, dict) else ""
        return "unknown（读不到）" + ((":" + str(_err)[:60]) if _err else "")
    _v = f.get("value")
    if isinstance(_v, dict):
        return str(_v)
    return str(_v)


def _m49486_stale_note(f: Any) -> str:
    if isinstance(f, dict) and f.get("status") == "stale":
        return "（stale：截至旧快照可能已过期）"
    if isinstance(f, dict) and f.get("status") == "downgraded":
        return "（downgraded：降级口径，不可当已确认）"
    return ""


def _m49486_hdr(snap: dict, category: str) -> str:
    _srcs = []
    for _s in (snap.get("sources") or []):
        if isinstance(_s, dict) and _s.get("name"):
            _srcs.append(str(_s.get("name")))
    _src_txt = ",".join(_srcs) if _srcs else "无可用来源"
    _as_of = str(snap.get("as_of") or "")
    return "（来源=只读事实快照[%s]；as_of=%s；类别=%s）" % (
        _src_txt, _as_of, category)


def _m49486_funnel_txt(f: Any) -> str:
    if _m49486_is_unknown(f):
        return "unknown（读不到）"
    _v = f.get("value") if isinstance(f.get("value"), dict) else {}
    return ("rounds=%s（窗口有效行数，分母 %s）；candidate=%s、admitted=%s、"
            "processed=%s、submitted=%s、submitted_to_approval=%s、"
            "llm_attempted=%s、llm_verified=%s、repaired=%s、parse_errors=%s") % (
        _v.get("rounds"), f.get("denominator") or "",
        _v.get("candidate"), _v.get("admitted"), _v.get("processed"),
        _v.get("submitted"), _v.get("submitted_to_approval"),
        _v.get("llm_attempted"), _v.get("llm_verified"), _v.get("repaired"),
        _v.get("parse_errors"))


def _m49486_render_problem_overview(snap: dict, facts: dict, missing: list,
                                    question: str) -> tuple:
    _cat = "problem_overview"
    _lines = ["自述问题总览" + _m49486_hdr(snap, _cat) + "："]
    _st = facts.get("scan.raw.total", {})
    _sh = facts.get("scan.raw.high", {})
    _sm = facts.get("scan.raw.medium", {})
    _sl = facts.get("scan.raw.low", {})
    if _m49486_is_unknown(_st):
        _lines.append("- 扫描器原始候选：unknown（读不到）；high/medium/low 同样读不到时只报 unknown，不编数。")
    else:
        _cav = " ".join(_st.get("caveats") or []) if isinstance(_st, dict) else ""
        _unc = ""
        _unc_m = re.search(r"存在 (\d+) 条 severity 未归类", _cav)
        if _unc_m:
            _unc = ("；存在 %s 条 severity 未归类（未计入 high/medium/low，total 以 items 为准）"
                    % _unc_m.group(1))
        elif "未归类" in _cav:
            _unc = "；有 severity 未归类条目（未计入 high/medium/low，total 以 items 为准）"
        _lines.append(
            "- 扫描器原始候选：%s 条（high=%s/medium=%s/low=%s；high/medium/low 是扫描器工具标签、未逐条证实，不是已确认缺陷）%s；状态=%s%s"
            % (_m49486_fact_val(_st), _m49486_fact_val(_sh),
               _m49486_fact_val(_sm), _m49486_fact_val(_sl), _unc,
               _m49486_fact_status(_st), _m49486_stale_note(_st)))
    _pt = facts.get("problem_pool.total", {})
    _pst = facts.get("problem_pool.by_status", {})
    _pv = facts.get("problem_pool.verified", {})
    _pf = facts.get("problem_pool.fixed", {})
    _pc = facts.get("problem_pool.claimed", {})
    if _m49486_is_unknown(_pt):
        _lines.append("- 问题池存量：unknown（读不到）；问题池与 scan.raw 不是同一本账。")
    else:
        _lines.append(
            "- 问题池存量 total=%s（by_status=%s；verified=%s、fixed=%s、claimed=%s）；问题池存量不是扫描原始候选，不能与 scan.raw 当同一本账；状态=%s%s"
            % (_m49486_fact_val(_pt), _m49486_fact_val(_pst),
               _m49486_fact_val(_pv), _m49486_fact_val(_pf),
               _m49486_fact_val(_pc), _m49486_fact_status(_pt),
               _m49486_stale_note(_pt)))
    _ev = facts.get("problem_pool.evidence_coverage", {})
    if _m49486_is_unknown(_ev):
        _lines.append("- 证据覆盖率：unknown（读不到）")
    else:
        _evv = _ev.get("value") if isinstance(_ev.get("value"), dict) else {}
        _lines.append(
            "- 证据覆盖率：%s/%s（覆盖率=%s，coverage=%s；分母=%s；missing=%s；ok 表示有可定位行，线索级工具标签不等于证据级）"
            % (_evv.get("ok"), _evv.get("total"), _ev.get("coverage"),
               _ev.get("coverage"), _ev.get("denominator"),
               _evv.get("missing")))
    _sc = facts.get("self_check.confirmed_defects", {})
    _lines.append(
        "- 已确认缺陷=%s（只计问题池 status=verified；0 不等于没有候选，扫描候选/claimed/fixed 均不计入）"
        % _m49486_fact_val(_sc))
    _ho = facts.get("health.overall", {})
    _hw = facts.get("health.weakest_dimension", {})
    _lines.append(
        "- 健康快照：overall=%s（%s）、最弱维度=%s（%s）；只读健康快照状态，不是医学式健康结论%s"
        % (_m49486_fact_val(_ho), _m49486_fact_status(_ho),
           _m49486_fact_val(_hw), _m49486_fact_status(_hw),
           _m49486_stale_note(_ho)))
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], []


def _m49486_render_self_review(snap: dict, facts: dict, missing: list,
                               question: str) -> tuple:
    _cat = "self_review"
    _lines = ["自审逻辑闭环与修复建议" + _m49486_hdr(snap, _cat) + "："]
    _t = facts.get("patch_queue.total", {})
    _p = facts.get("patch_queue.pending", {})
    _ph = facts.get("patch_queue.pending_high", {})
    _v = facts.get("patch_queue.verified", {})
    _a = facts.get("patch_queue.approved", {})
    _lines.append(
        "- 补丁队列(patch_queue)：total=%s、pending=%s、pending_high=%s、verified=%s（%s，verified≠approved≠已应用）、approved=%s（仅人工正面批准）%s"
        % (_m49486_fact_val(_t), _m49486_fact_val(_p),
           _m49486_fact_val(_ph), _m49486_fact_val(_v),
           _m49486_fact_status(_v), _m49486_fact_val(_a),
           _m49486_stale_note(_v)))
    _f24 = facts.get("repair_funnel.24h", {})
    _f7 = facts.get("repair_funnel.7d", {})
    _lines.append("- 判据层 24h：" + _m49486_funnel_txt(_f24)
                  + "；快照未含 filtered 细分（不编造）。")
    _lines.append("- 判据层 7d：" + _m49486_funnel_txt(_f7))
    _lines.append(
        "- 建议：先人工裁决 pending（尤其 pending_high）并核对 approved 为 0 的堵点；再核对判据层 candidate→admitted→processed→submitted 的丢失环节；对 submitted 后未 repaired 的部分补独立验证（llm_verified 受外审 P1-01/EXT-02-04 影响，不计 confirmed）。审批/执行卡住，不等于不可修。")
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], []


def _m49486_collect_code_evidence(question: str) -> list:
    try:
        _ev = extract_code_evidence(str(question or ""), "", limit=3)
    except Exception as _m49486_e:
        _m49485_note_exc(_m49486_e)
        return []
    if not isinstance(_ev, list):
        return []
    _out: list = []
    for _it in _ev:
        if (isinstance(_it, dict) and str(_it.get("path") or "").strip()
                and _it.get("line") is not None):
            _out.append(_it)
        if len(_out) >= 3:
            break
    return _out


def _m49486_render_root_cause(snap: dict, facts: dict, missing: list,
                              question: str) -> tuple:
    _cat = "root_cause"
    _lines = ["运行问题根因分析" + _m49486_hdr(snap, _cat) + "："]
    _ho = facts.get("health.overall", {})
    _st = facts.get("scan.raw.total", {})
    _pt = facts.get("problem_pool.total", {})
    _pv = facts.get("problem_pool.verified", {})
    _pf = facts.get("problem_pool.fixed", {})
    _pc = facts.get("problem_pool.claimed", {})
    _sc = facts.get("self_check.confirmed_defects", {})
    _lines.append(
        "- 已读快照事实：健康=%s、扫描器原始候选=%s、问题池 total=%s（verified=%s、fixed=%s、claimed=%s）、已确认缺陷=%s；这些是快照事实，不是根因结论。"
        % (_m49486_fact_val(_ho), _m49486_fact_val(_st),
           _m49486_fact_val(_pt), _m49486_fact_val(_pv),
           _m49486_fact_val(_pf), _m49486_fact_val(_pc),
           _m49486_fact_val(_sc)))
    _ev = _m49486_collect_code_evidence(question)
    _refs: list = []
    if _ev:
        for _it in _ev:
            _ref = "%s:%s" % (_it.get("path"), _it.get("line"))
            _snip = str(_it.get("snippet") or "").replace("\n", " ")[:80]
            _lines.append("- 代码证据（evidence_ref=code_evidence|%s）：%s%s" % (
                _ref, _ref, (" — " + _snip) if _snip else ""))
            _refs.append("code_evidence|" + _ref)
    else:
        _lines.append(
            "- 代码证据：无代码证据（当前没有代码证据），不能判断根因；已读到的日志/池事实见上，缺口=缺少可定位日志/代码证据及 unknown 键。")
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], _refs


def _m49486_q_numbers(question: str) -> list:
    _nums = re.findall(r"\d+", str(question or ""))
    _out: list = []
    for _n in _nums:
        if _n not in _out:
            _out.append(_n)
        if len(_out) >= 8:
            break
    return _out


def _m49486_render_scan_claim(snap: dict, facts: dict, missing: list,
                              question: str) -> tuple:
    _cat = "scan_claim"
    _lines = ["扫描数字校正与修复建议" + _m49486_hdr(snap, _cat) + "："]
    _st = facts.get("scan.raw.total", {})
    _sh = facts.get("scan.raw.high", {})
    _sm = facts.get("scan.raw.medium", {})
    _sl = facts.get("scan.raw.low", {})
    _pt = facts.get("problem_pool.total", {})
    _pv = facts.get("problem_pool.verified", {})
    _pf = facts.get("problem_pool.fixed", {})
    _pc = facts.get("problem_pool.claimed", {})
    _sc = facts.get("self_check.confirmed_defects", {})
    _ev = facts.get("problem_pool.evidence_coverage", {})
    _nums = _m49486_q_numbers(question)
    if _nums:
        _lines.append(
            "- 你口述的数字（%s）与当前只读快照不一致，以当前快照为准：扫描器原始候选=%s 条（high=%s/medium=%s/low=%s）；high 是扫描器工具标签，未逐条证实（high/medium/low 都是扫描器标签），不是已确认缺陷。"
            % ("/".join(_nums), _m49486_fact_val(_st),
               _m49486_fact_val(_sh), _m49486_fact_val(_sm),
               _m49486_fact_val(_sl)))
    else:
        _lines.append(
            "- 以当前只读快照为准：扫描器原始候选=%s 条（high=%s/medium=%s/low=%s）；high 是扫描器工具标签，未逐条证实。"
            % (_m49486_fact_val(_st), _m49486_fact_val(_sh),
               _m49486_fact_val(_sm), _m49486_fact_val(_sl)))
    _lines.append(
        "- 拆分口径：raw 原始候选=%s；问题池存量 total=%s（verified=%s、fixed=%s、claimed=%s）；已确认缺陷=%s（verified 才计确认，raw/claimed/fixed 不计入）；证据覆盖率=%s。"
        % (_m49486_fact_val(_st), _m49486_fact_val(_pt),
           _m49486_fact_val(_pv), _m49486_fact_val(_pf),
           _m49486_fact_val(_pc), _m49486_fact_val(_sc),
           _m49486_fact_val(_ev)))
    _lines.append(
        "- security_B324（weak MD5/SHA1）需先核对代码再判断；内容寻址/去重哈希不等于安全漏洞。建议先核证据再修（先核对证据后再决定是否修复），不按未证实 high 做修复承诺。")
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], []


def _m49486_render_optimization(snap: dict, facts: dict, missing: list,
                                question: str) -> tuple:
    _cat = "optimization_status"
    _lines = ["优化逻辑是否停摆" + _m49486_hdr(snap, _cat) + "："]
    _t = facts.get("patch_queue.total", {})
    _p = facts.get("patch_queue.pending", {})
    _ph = facts.get("patch_queue.pending_high", {})
    _v = facts.get("patch_queue.verified", {})
    _a = facts.get("patch_queue.approved", {})
    _ia = facts.get("patch_queue.invalid_approved", {})
    _f24 = facts.get("repair_funnel.24h", {})
    _f7 = facts.get("repair_funnel.7d", {})
    _all_unk_r7 = (_m49486_is_unknown(_t) and _m49486_is_unknown(_f24)
                   and _m49486_is_unknown(_f7))
    if _all_unk_r7:
        _lines.append(
            "- 补丁队列与判据层当前 unknown（读不到），无法判断优化是否停摆；不能据此说系统不可修。")
    else:
        _lines.append(
            "- 补丁队列(patch_queue)：total=%s、pending=%s、pending_high=%s、verified=%s（降级口径）、approved=%s、invalid_approved=%s；执行/审批停住，不是不可修，堵点在 pending 与 approved=%s。"
            % (_m49486_fact_val(_t), _m49486_fact_val(_p),
               _m49486_fact_val(_ph), _m49486_fact_val(_v),
               _m49486_fact_val(_a), _m49486_fact_val(_ia),
               _m49486_fact_val(_a)))
        _lines.append("- 判据层 24h：" + _m49486_funnel_txt(_f24))
        _lines.append("- 判据层 7d：" + _m49486_funnel_txt(_f7))
    _cl = facts.get("learning.code_learning", {})
    if _m49486_is_unknown(_cl):
        _lines.append("- 代码学习进度：unknown（读不到）")
    else:
        _cv = _cl.get("value") if isinstance(_cl.get("value"), dict) else {}
        _lines.append(
            "- 代码学习进度：state=%s、understood=%s/total_methods=%s、coverage=%s（覆盖率）、age_sec=%s（%s）"
            % (_cv.get("state"), _cv.get("understood"),
               _cv.get("total_methods"), _cl.get("coverage"),
               _cv.get("age_sec"), _m49486_fact_status(_cl)
               + _m49486_stale_note(_cl)))
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], []


def _m49486_render_learning(snap: dict, facts: dict, missing: list,
                            question: str) -> tuple:
    _cat = "learning_status"
    _lines = ["学习与验证状态" + _m49486_hdr(snap, _cat) + "："]
    _cl = facts.get("learning.code_learning", {})
    if _m49486_is_unknown(_cl):
        _lines.append("- 代码学习：unknown（读不到）")
    else:
        _cv = _cl.get("value") if isinstance(_cl.get("value"), dict) else {}
        _lines.append(
            "- 代码学习：state=%s、understood=%s/total_methods=%s、coverage=%s（覆盖率）、age_sec=%s、source=%s（%s%s）；覆盖率只表示已理解方法占比，不代表全部掌握。"
            % (_cv.get("state"), _cv.get("understood"),
               _cv.get("total_methods"), _cl.get("coverage"),
               _cv.get("age_sec"), _cv.get("source"),
               _m49486_fact_status(_cl), _m49486_stale_note(_cl)))
    _vf = facts.get("learning.verify_feedback", {})
    if _m49486_is_unknown(_vf):
        _lines.append("- 验证反馈：unknown（读不到）")
    else:
        _vv = _vf.get("value") if isinstance(_vf.get("value"), dict) else {}
        _lines.append(
            "- 验证反馈(verify_feedback)：applied_total=%s、passed_true=%s、passed_false=%s、passed_none=%s、last_at=%s；unmapped/ambiguous/written 保持 null（台账无字段、未记录，不当作 0）；状态=%s%s；仅 applied 状态翻转台账，外审 LOG-03-01 未修前不得据此宣称反馈失败/效率。"
            % (_vv.get("applied_total"), _vv.get("passed_true"),
               _vv.get("passed_false"), _vv.get("passed_none"),
               _vv.get("last_at"), _m49486_fact_status(_vf),
               _m49486_stale_note(_vf)))
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], []


def _m49486_render_search_quality(snap: dict, facts: dict, missing: list,
                                  question: str) -> tuple:
    _cat = "search_quality"
    _lines = ["搜索质量判断" + _m49486_hdr(snap, _cat) + "："]
    _lines.append(
        "- 当前只读快照不含搜索失败/超时/长持有统计，无法判断控制器搜索质量，需要搜索统计来源后才能评估。")
    _lines.append(
        "- ConnectTimeout 属网络异常，不是安全拒绝/重定向拒绝；不能把网络异常误记为安全拦截，也不编造搜索统计读数。")
    _lines.append(
        "- 可确认的是：搜索统计来源当前缺失（unknown），无法基于现有事实加强具体优化。")
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), [], []


def _m49486_render_external_claim(snap: dict, facts: dict, missing: list,
                                  question: str) -> tuple:
    _cat = "external_claim"
    _kinds = _m49486_external_kinds(question)
    if not _kinds:
        _kinds = ["readback", "consumption", "test_result", "empty_patch"]
    _lines = ["外审风险字段降级说明" + _m49486_hdr(snap, _cat) + "："]
    _warn: list = []
    for _k in _kinds:
        _d = downgrade_external_claim(_k)
        _reason = str(_d.get("reason") or "unknown")
        if _reason not in _warn:
            _warn.append(_reason)
        _lines.append(
            "- %s：status=%s、reason=%s；%s（当前不可信/未确认，不得当作已确认结论）"
            % (_k, _d.get("status"), _reason, _d.get("description")))
    _v = facts.get("patch_queue.verified", {})
    _vf = facts.get("learning.verify_feedback", {})
    _pg = facts.get("identity.presence_global", {})
    _lines.append(
        "- 现有降级事实：patch_queue.verified=%s（%s）、learning.verify_feedback=%s（%s）、identity.presence_global=%s（%s）；这些字段按降级口径展示，不作为已确认结论。"
        % (_m49486_fact_val(_v), _m49486_fact_status(_v),
           _m49486_fact_val(_vf), _m49486_fact_status(_vf),
           _m49486_fact_val(_pg), _m49486_fact_status(_pg)))
    if missing:
        _lines.append("- 读不到（unknown）的事实键：" + ",".join(missing))
    return "\n".join(_lines), _warn, []


_M49486_RENDERERS = {
    "problem_overview": _m49486_render_problem_overview,
    "self_review": _m49486_render_self_review,
    "root_cause": _m49486_render_root_cause,
    "scan_claim": _m49486_render_scan_claim,
    "optimization_status": _m49486_render_optimization,
    "learning_status": _m49486_render_learning,
    "search_quality": _m49486_render_search_quality,
    "external_claim": _m49486_render_external_claim,
}


def _m49486_render_answer(category: str, question: str, facts: dict,
                          snap: dict, missing: list, now: float) -> tuple:
    _fn = _M49486_RENDERERS.get(category)
    if not callable(_fn):
        return ("当前无法渲染该自述类别（unknown）。", [], [])
    return _fn(snap, facts, missing, question)


def m49486_self_report_try_impl(self: Any, ctx: Any) -> dict | None:
    """493.486 WP3：PulseInnerWorld 受控路由执行体（由 `_m49486_self_report_try` 委托）。

    门控默认关：任一开关 False 立即返回 None（不读文件/不写日志/不 import 重型模块）。
    """
    try:
        import config as _m49486_c
        if not bool(getattr(_m49486_c, "M49486_SELF_REPORT_ROUTE", False)):
            return None
        if not bool(getattr(_m49486_c, "M49485_SELF_REPORT_BUS", False)):
            return None
    except Exception as _m49486_gate:
        _m49485_note_exc(_m49486_gate)
        return None
    try:
        from nucleus.const import InferenceEvent as _m49486_IE
        _q = str(getattr(ctx, "question", "") or "")
        _pl = getattr(ctx, "payload", None)
        _pl = _pl if isinstance(_pl, dict) else {}
        _user = str(getattr(ctx, "user_name", "") or "")
        _sctx = session_ctx_from_payload(_pl, message_user=_user)
        _res = SelfReportBus().answer(_q, session_ctx=_sctx)
        if not isinstance(_res, dict) or _res.get("route") != "self_report":
            return None
        _ans = str(_res.get("answer") or "").strip()
        if not _ans:
            return None
        _facts = _res.get("facts") if isinstance(_res.get("facts"), dict) else {}
        _refs = _res.get("evidence_refs") if isinstance(
            _res.get("evidence_refs"), list) else []
        _refs = [str(_x) for _x in _refs[:5] if str(_x).strip()]
        _has_unknown = any(
            isinstance(_f, dict) and _f.get("status") == "unknown"
            for _f in _facts.values())
        if _has_unknown:
            _conf = 0.65
        elif _refs:
            _conf = 0.82
        else:
            _conf = 0.5
        _category = str(_res.get("category") or "")
        _miss = _res.get("missing") if isinstance(_res.get("missing"), list) else []
        _warns = _res.get("warnings") if isinstance(_res.get("warnings"), list) else []
        _cid = str(getattr(ctx, "correlation_id", "") or "")
        _cache = getattr(self, "_cache_inference", None)
        if callable(_cache):
            _cache(_q, _ans, _user)
        _trace = getattr(self, "_trace_inference", None)
        if callable(_trace):
            _start = getattr(ctx, "_reasoning_start_time", None)
            try:
                _dur = (max(0.0, time.time() - float(_start))
                        if _start is not None else 0.0)
            except (TypeError, ValueError, OverflowError) as _m49486_dur:
                _m49485_note_exc(_m49486_dur)
                _dur = 0.0
            _trace(_q, _ans, "self_report", _conf, _user,
                   duration=_dur,
                   complexity=getattr(ctx, "_question_complexity", 0.3),
                   tuning_hint="M49486 self_report 受控路由",
                   correlation_id=_cid)
        _strat = _pl.get("strategy_context", {})
        if not isinstance(_strat, dict):
            _strat = {}
        _emit_payload = {
            "question": _q, "answer": _ans, "method": "self_report",
            "confidence": _conf, "user_name": _user,
            "correlation_id": _cid, "source": "inner_world",
            "strategy_applied": _strat,
            "final_answer_source": "local",
            "final_answer_evidence_list": _refs[:5],
            "applied_proposals": [], "external_unverified": False,
            "category": _category, "facts_missing": list(_miss),
            "warnings": list(_warns),
        }
        self._emit(_m49486_IE.RESULT, _emit_payload, priority=7, layer="L2")
        return {
            "status": "self_report", "method": "self_report",
            "answer": _ans, "final_answer_source": "local",
            "final_answer_evidence_list": _refs[:5],
            "applied_proposals": [], "external_unverified": False,
            "category": _category, "confidence": _conf,
            "facts_missing": list(_miss), "warnings": list(_warns),
        }
    except Exception as _m49486_e:
        try:
            from nucleus.const import LogLevel as _m49486_LL
            _log = getattr(self, "_log", None)
            if callable(_log):
                _log(_m49486_LL.WARNING,
                     "[493.486] self_report 受控路由失败，落回原链: %s: %s"
                     % (type(_m49486_e).__name__, _m49486_e))
        except Exception as _m49486_loge:
            _m49485_note_exc(_m49486_loge)
        return None
