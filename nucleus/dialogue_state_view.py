# -*- coding: utf-8 -*-
"""493.403 WP-A：DialogueStateView 只读聚合（同进程内存快照，不建库/不写盘/不读生产数据）。"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

_LOG = logging.getLogger(__name__)
SCHEMA_VERSION = "dialogue_state_view_v1"
STALE_MS = 200.0
_TTL_SEC = 120.0
_VALID_ANSWER_SOURCES = ("local", "external_correction", "external_generation")
_LOCAL_SOURCES = frozenset((
    "cortex", "cortex_watchdog", "cortex_offline_fallback", "cortex_risk_terminate",
    "crisis_referral", "visual_cortex", "cortex_fallback"))
_LOCAL_INNER_METHODS = frozenset((
    "direct_answer", "meta_dialog", "experience_replay", "contemplation_match",
    "safe_fallback", "local", "simple_query_local", "rule_reason", "offline_local"))


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _clip(v: Any, limit: int) -> str:
    return "" if v is None else str(v)[:limit]


def answer_source_of(source: Any, method: Any = "", is_remediation: bool = False) -> str | None:
    """answer_source 只允许三值或 None（不猜、不输出 unknown/local_fallback）。"""
    _src = str(source or "")
    if _src == "lung":
        if is_remediation is True:
            return "external_correction"
        return "external_generation"
    if _src in ("cortex", "cortex_watchdog", "cortex_offline_fallback",
                "cortex_risk_terminate", "crisis_referral", "visual_cortex", "cortex_fallback"):
        return "local"
    if _src == "inner_world":
        if str(method or "") in _LOCAL_INNER_METHODS:
            return "local"
        return None
    if _src in _VALID_ANSWER_SOURCES:
        return _src
    return None


def _last_evidence_ids(*sources) -> list:
    _out = []
    for _src in sources:
        _vals = None
        if isinstance(_src, dict):
            _vals = _src.get("evidence_ids", _src.get("last_evidence_ids"))
            if _vals is None and isinstance(_src.get("evidence"), list):
                _vals = [x.get("id") if isinstance(x, dict) else x for x in _src["evidence"]]
        elif isinstance(_src, (list, tuple)):
            _vals = _src
        if isinstance(_vals, (list, tuple)):
            for _x in _vals:
                _s = _clip(_x, 80)
                if _s and _s not in _out:
                    _out.append(_s)
                if len(_out) >= 5:
                    return _out
    return _out[:5]


def build_dialogue_state_view(cid="", *, correlation_id="", cortex=None, snapshot=None,
                              trace_row=None, inference_trace=None, now=None,
                              elapsed_ms=None, **kwargs) -> dict:
    """只读同进程聚合对话态；不写盘不阻塞；耗时超 200ms 标 stale。"""
    _t0 = time.perf_counter()
    _cid = str(cid or correlation_id or "")
    _snap = snapshot if isinstance(snapshot, dict) else {}
    _tr = trace_row if isinstance(trace_row, dict) else {}
    _c = cortex
    if not _cid:
        _cid = str(_snap.get("cid") or _tr.get("correlation_id") or "")
    _now = float(now) if _num(now) else time.time()
    _session = str(_snap.get("session_id") or kwargs.get("session_id") or "")
    if not _session and _c is not None:
        try:
            _s = getattr(_c, "_session_id", "") or ""
            _session = str(_s)
        except Exception as _edsv:
            _LOG.debug("dialogue_state_view session fallback: %s", type(_edsv).__name__)
            _session = ""

    # ---- last_turn：snapshot/trace_row/cortex 内存 ----
    _lt_in = _snap.get("last_turn") if isinstance(_snap.get("last_turn"), dict) else None
    _ctx_m = {}
    if _c is not None:
        try:
            _d = getattr(_c, "_m345_dialog_ctx", None)
            if isinstance(_d, dict) and _cid:
                _ctx_m = dict(_d.get(_cid) or {})
        except Exception as _edcv:
            _LOG.debug("dialogue_state_view ctx fallback: %s", type(_edcv).__name__)
            _ctx_m = {}
    _q = (_lt_in or {}).get("question") or _snap.get("question") or _tr.get("user_question") or _ctx_m.get("question") or ""
    _ans = (_lt_in or {}).get("answer_preview") or _snap.get("answer_preview") or _tr.get("answer_preview") or _snap.get("answer") or ""
    _method = str(((_lt_in or {}).get("method") or _snap.get("method")
                   or _tr.get("method") or _ctx_m.get("method") or ""))
    _src = ((_lt_in or {}).get("source") or _snap.get("source") or _tr.get("source")
            or _ctx_m.get("source") or "")
    _is_rem = bool((_lt_in or {}).get("is_remediation") or _snap.get("is_remediation") or False)
    _ans_src = None
    if _lt_in and "answer_source" in _lt_in:
        _cand = _lt_in.get("answer_source")
        _ans_src = _cand if _cand in _VALID_ANSWER_SOURCES else None
    elif "answer_source" in _snap:
        _cand = _snap.get("answer_source")
        _ans_src = _cand if _cand in _VALID_ANSWER_SOURCES else None
    else:
        _ans_src = answer_source_of(_src, _method, _is_rem)
    # finished 由 stage/_finish_one 或 Cortex 护栏 done 集合派生
    _finished = False
    if _lt_in and isinstance(_lt_in.get("finished"), bool):
        _finished = _lt_in["finished"]
    elif isinstance(_snap.get("finished"), bool):
        _finished = _snap["finished"]
    elif isinstance(_tr.get("finished"), bool):
        _finished = _tr["finished"]
    elif str(_tr.get("stage") or "") == "finished":
        _finished = True
    if not _finished and _c is not None and _cid:
        try:
            _ds = getattr(_c, "_dialog_output_done_set", None)
            if isinstance(_ds, (set, frozenset)) and _cid in _ds:
                _finished = True
        except Exception as _edfv:
            _LOG.debug("dialogue_state_view finished fallback: %s", type(_edfv).__name__)
    _completed = (_lt_in or {}).get("completed_at", _snap.get("completed_at", _tr.get("completed_at")))
    if not _num(_completed):
        _completed = float(_tr.get("ts")) if _finished and _num(_tr.get("ts")) else None
    _has_lt = any([str(_q).strip(), str(_ans).strip(), _method, _tr, bool(_lt_in), bool(_ctx_m)])
    _last_turn = None
    if _has_lt:
        _last_turn = {
            "question": _clip(_q, 120),
            "answer_preview": _clip(_ans, 120),
            "finished": bool(_finished),
            "method": _clip(_method, 80),
        }
        if _ans_src is not None:
            _last_turn["answer_source"] = _ans_src
        else:
            _last_turn["answer_source"] = None
        if _num(_completed):
            _last_turn["completed_at"] = float(_completed)
        if _cid:
            _last_turn["cid"] = _cid

    # ---- in_flight / queued_count / pending_refs：沿用 Cortex TTL 120s / 销账集合 ----
    _inflight = None
    _queued_data = []
    _pending_refs = []
    _since = None
    if _c is not None:
        try:
            _open = getattr(_c, "_m387_user_turn_open", None)
            if isinstance(_open, dict):
                for _k in [k for k, v in list(_open.items())
                           if _now - float(v or 0) > _TTL_SEC]:
                    _open.pop(_k, None)
                _ds = getattr(_c, "_dialog_output_done_set", None)
                _live = [(k, float(v or 0)) for k, v in _open.items()
                         if not (isinstance(_ds, (set, frozenset)) and k in _ds)]
                if _live:
                    _live.sort(key=lambda kv: kv[1])
                    _inflight = {"cid": str(_live[0][0])[:80], "since": _live[0][1]}
                    _since = _live[0][1]
            if _inflight is None:
                _pi = getattr(_c, "_pending_inner_world", None)
                if isinstance(_pi, dict) and _pi:
                    _k = next(iter(_pi))
                    _ctx_i = _pi.get(_k) or {}
                    _ts = _ctx_i.get("timestamp") if isinstance(_ctx_i, dict) else None
                    if _num(_ts) and _now - float(_ts) <= 600.0:
                        _inflight = {"cid": str(_k)[:80], "since": float(_ts)}
                        _since = float(_ts)
            _dq = getattr(_c, "_dialog_queue", None)
            if _dq is not None:
                _queued_data = [str(x) for x in list(_dq)]
            _pm = getattr(_c, "_pending_messages", None)
            if isinstance(_pm, dict):
                for _k in _pm:
                    if str(_k) not in _queued_data:
                        _pending_refs.append(str(_k))
            _pending_refs = _queued_data[:3] if _queued_data else _pending_refs[:3]
        except Exception as _edqv:
            _LOG.debug("dialogue_state_view queue fallback: %s", type(_edqv).__name__)
    if not _queued_data and isinstance(_snap.get("queued_count"), int):
        _queued_data = [""] * max(0, min(5, int(_snap["queued_count"])))
    elif "queued_count" in _snap and not _queued_data:
        try:
            _queued_data = [""] * max(0, min(5, int(_snap["queued_count"])))
        except (TypeError, ValueError) as _edqc:
            _LOG.debug("dialogue_state_view queued_count invalid: %s", type(_edqc).__name__)
    if isinstance(_snap.get("pending_refs"), list) and not _pending_refs:
        _pending_refs = [str(x) for x in _snap["pending_refs"]][:3]
    _queued_count = min(5, len(_queued_data))
    if isinstance(_snap.get("in_flight"), dict) and _inflight is None:
        _if = _snap["in_flight"]
        _inflight = {"cid": str(_if.get("cid") or "")[:80],
                     "since": float(_if["since"]) if _num(_if.get("since")) else _now}

    # ---- last_evidence_ids：仅真实来源，取不到 [] ----
    _ev = _last_evidence_ids(
        _snap.get("last_evidence_ids"), _snap.get("evidence_ids"),
        _tr.get("evidence_ids"), _tr.get("evidence"),
        inference_trace.get("last_evidence_ids") if isinstance(inference_trace, dict) else inference_trace,
        _lt_in.get("evidence_ids") if isinstance(_lt_in, dict) else None,
        kwargs.get("evidence_ids"))
    if _c is not None and not _ev:
        try:
            _it = getattr(_c, "_inference_trace", None)
            if isinstance(_it, (list, tuple)):
                _ev = _last_evidence_ids(_it[-5:])
            elif _it is not None and hasattr(_it, "last_evidence_ids"):
                _ev = _last_evidence_ids(getattr(_it, "last_evidence_ids"))
        except Exception as _edev:
            _LOG.debug("dialogue_state_view evidence fallback: %s", type(_edev).__name__)
            _ev = []

    # ---- freshness 与 stale ----
    if _num(elapsed_ms):
        _ms = float(elapsed_ms)
    else:
        _ms = max(0.0, (time.perf_counter() - _t0) * 1000.0)
    _stale = _ms > STALE_MS
    _last_err = _snap.get("last_error")
    _last_err = _clip(_last_err, 200) if _last_err else None
    if _stale and not _last_err:
        _last_err = f"stale:{int(_ms)}ms>200ms"
    _view = {
        "schema_version": SCHEMA_VERSION,
        "cid": _cid[:120],
        "session_id": _session[:120],
        "state_freshness_ms": round(float(_ms), 3),
        "stale": bool(_stale),
        "last_turn": _last_turn,
        "in_flight": _inflight,
        "queued_count": int(_queued_count),
        "pending_refs": _pending_refs[:3],
        "last_evidence_ids": _ev[:5],
        "last_error": _last_err,
    }
    return _view


def validate_dialogue_state_view(view: Any) -> tuple[bool, str]:
    if not isinstance(view, dict):
        return False, "not_dict"
    for k in ("cid", "last_turn", "state_freshness_ms"):
        if k not in view:
            return False, f"missing:{k}"
    if view.get("schema_version") != SCHEMA_VERSION:
        return False, "schema_version"
    if not isinstance(view.get("cid"), str):
        return False, "cid"
    if not _num(view.get("state_freshness_ms")) or float(view["state_freshness_ms"]) < 0:
        return False, "state_freshness_ms"
    _lt = view.get("last_turn")
    if _lt is not None:
        if not isinstance(_lt, dict):
            return False, "last_turn"
        if len(str(_lt.get("question") or "")) > 120:
            return False, "question_len"
        if len(str(_lt.get("answer_preview") or "")) > 120:
            return False, "answer_preview_len"
        if "finished" in _lt and not isinstance(_lt["finished"], bool):
            return False, "finished"
        _as = _lt.get("answer_source")
        if _as is not None and _as not in _VALID_ANSWER_SOURCES:
            return False, "answer_source"
    if not isinstance(view.get("queued_count", 0), int) or not (0 <= int(view.get("queued_count", 0)) <= 5):
        return False, "queued_count"
    if len(view.get("pending_refs") or []) > 3:
        return False, "pending_refs"
    if len(view.get("last_evidence_ids") or []) > 5:
        return False, "last_evidence_ids"
    if view.get("last_error") is not None and len(str(view.get("last_error"))) > 200:
        return False, "last_error"
    return True, ""


def dialogue_state_digest(view: dict, max_preview: int = 80) -> dict | None:
    """trace 摘要：answer_preview ≤80；不含全文对话/用户原文；非法返回 None。"""
    _ok, _ = validate_dialogue_state_view(view)
    if not _ok:
        return None
    _lt = view.get("last_turn")
    _lt_d = None
    if isinstance(_lt, dict):
        _lt_d = {
            "question": _clip(_lt.get("question"), 120),
            "answer_preview": _clip(_lt.get("answer_preview"), max_preview),
            "finished": bool(_lt.get("finished")),
            "method": _clip(_lt.get("method"), 64),
            "answer_source": _lt.get("answer_source") if _lt.get("answer_source") in _VALID_ANSWER_SOURCES else None,
        }
        if _num(_lt.get("completed_at")):
            _lt_d["completed_at"] = float(_lt["completed_at"])
        if _lt.get("cid"):
            _lt_d["cid"] = _clip(_lt.get("cid"), 80)
    _if = view.get("in_flight")
    return {
        "schema_version": SCHEMA_VERSION,
        "cid": _clip(view.get("cid"), 80),
        "state_freshness_ms": float(view.get("state_freshness_ms") or 0.0),
        "stale": bool(view.get("stale")),
        "answer_preview": _clip((_lt or {}).get("answer_preview"), max_preview) if isinstance(_lt, dict) else "",
        "last_turn": _lt_d,
        "in_flight": ({"cid": _clip(_if.get("cid"), 80),
                       "since": float(_if["since"]) if _num(_if.get("since")) else 0.0}
                      if isinstance(_if, dict) else None),
        "queued_count": int(view.get("queued_count") or 0),
        "pending_refs": [_clip(x, 80) for x in (view.get("pending_refs") or [])[:3]],
        "last_evidence_ids": [_clip(x, 80) for x in (view.get("last_evidence_ids") or [])[:5]],
        "last_error": _clip(view.get("last_error"), 200) if view.get("last_error") else None,
    }
