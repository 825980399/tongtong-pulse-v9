# -*- coding: utf-8 -*-
"""dialogue_process_trace —— 426 刀5：把「对话中间过程」真正落盘。

为什么要有它
------------
改前这些中间结果**只散落在日志行里**，且每样只露一角：
  · QICA 只打 `语义理解: intent=... confidence=... method=...`
  · 皮层只打 `QICA意图路由: 建议方法=... 知识路径=[...]`
  · 情绪只进 `_current_emotion` 内存变量
  · 经验命中只打 DEBUG 一行
  · 渠道只有 `[353均衡] picked=...` 那一行，且**没有 correlation_id**，
    无法与某一次对话对上。
于是"这一轮到底识别成什么、拿了哪些知识、命中了哪条经验"事后不可复原。

记录边界（一次对话一条）
------------------------
`begin()` 在 QICA 分类结果落地时开一条；`stamp()` 在路由阶段补中间结果；
`finish()` 在 `InferenceEvent.RESULT` 回来时收口（带方法、答案预览、端到端耗时）。

落盘：`data/experience/dialogue_process_YYYYMMDD.jsonl`，**append-only**，
一行一条 JSON。不重写、不聚合、不压缩 —— 便于直接 grep / 用 jq 过滤。

刻意不存什么
------------
不存 prompt 全文、不存回答全文（只留 120 字预览）、不存文件内容/代码块、
不存 strategy_context 整块。一句话：**存判据，不存素材**。

三个硬约束
----------
1. 永不抛异常（任何失败都只是少一条记录，绝不影响对话）；
2. 有界：pending 最多 `_MAX_PENDING` 条，超了把最旧的以 `stage=dropped_overflow`
   收口；超 `_TTL_SEC` 未收口的以 `stage=dropped_stale` 收口，防内存泄漏；
3. 可关：`config.ENABLE_M426_DIALOGUE_TRACE=False` ⇒ 完全静默、不建文件。
"""

from __future__ import annotations

import datetime
import json
import math
import os
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("DialogueProcessTrace")

#: 项目根（本文件在 nucleus/ 下）
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 未收口记录上限（一次对话一条；正常并发几十条，200 足够）
_MAX_PENDING = 200
#: 未收口记录的存活上限（秒）：推理最长 30-50s，10 分钟足够兜住
_TTL_SEC = 600
#: 单条记录里各列表字段的最大长度（存判据，不存素材）
_MAX_LIST = 10
#: 文本字段截断
_MAX_TEXT = 200


def _cfg(name: str, default: Any) -> Any:
    try:
        import config
        return getattr(config, name, default)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_cfg", level="debug")
        return default


def enabled() -> bool:
    """总开关（`ENABLE_M426_DIALOGUE_TRACE`，默认 True）。"""
    return bool(_cfg("ENABLE_M426_DIALOGUE_TRACE", True))


def _root() -> str:
    """数据根。测试用 `M426_TRACE_ROOT` 显式注入（铁律 38：先改路径）。"""
    _env = os.environ.get("M426_TRACE_ROOT")
    if _env:
        return os.path.abspath(os.path.normpath(_env))
    return _ROOT


def _out_dir() -> str:
    return os.path.join(_root(), "data", "experience")


# ------------------------------------------------------------------ ★493.420 A158：测试 cid 有界注册表
_M420_TEST_CIDS_LOCK = threading.Lock()
_M420_TEST_CIDS: dict[str, dict] = {}
_M420_TEST_CIDS_CAP = 512


def mark_test_cid(cid: str, actor_role: str = "") -> bool:
    """登记测试轮 correlation_id（线程安全、上限 512、按插入序淘汰最旧）。"""
    _c = str(cid or "").strip()
    if not _c:
        return False
    try:
        with _M420_TEST_CIDS_LOCK:
            if len(_M420_TEST_CIDS) >= _M420_TEST_CIDS_CAP and _c not in _M420_TEST_CIDS:
                while len(_M420_TEST_CIDS) >= _M420_TEST_CIDS_CAP:
                    _oldest = next(iter(_M420_TEST_CIDS), None)
                    if _oldest is None:
                        break
                    _M420_TEST_CIDS.pop(_oldest, None)
            _M420_TEST_CIDS[_c] = {"actor_role": str(actor_role or "")[:32],
                                   "ts": time.time()}
        return True
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::mark_test_cid", level="debug")
        return False


def is_test_cid(cid: str) -> bool:
    """判断该 correlation_id 是否测试轮登记（供记忆/知识/trace 隔离）。"""
    _c = str(cid or "").strip()
    if not _c:
        return False
    try:
        with _M420_TEST_CIDS_LOCK:
            return _c in _M420_TEST_CIDS
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::is_test_cid", level="debug")
        return False


def out_path(now: float | None = None) -> str:
    """当天的 jsonl 路径（按本地日期切分，跨天自动换文件）。"""
    _t = time.localtime(float(now if now is not None else time.time()))
    return os.path.join(_out_dir(), "dialogue_process_{}.jsonl".format(time.strftime("%Y%m%d", _t)))


# ------------------------------------------------------------------ ★493.416 S2：影子异步旁路 JSONL
_SHADOW_LOCK = threading.Lock()
_SHADOW_ASYNC_PREFIX = "dialogue_process_shadow_async_"
_SHADOW_ASYNC_SCHEMA_VERSION = 1
_SHADOW_ASYNC_STATES = ("done", "timeout", "rejected", "dedup", "error")
_SHADOW_ASYNC_ALLOWED_FIELDS = (
    "ts", "ts_text", "correlation_id", "state", "elapsed_ms", "deadline_s",
    "local_intent", "local_conf", "llm_intent", "llm_conf", "llm_method",
    "llm_paths", "gate_ok", "gate_why", "applied", "reject_reason",
    "proposal_digest", "provider", "model", "prompt_version",
    "content_sha1_12", "content_len", "schema_version",
)


def _m416_float(value: Any, default: float = 0.0) -> float:
    try:
        _v = float(value)
        return _v if math.isfinite(_v) else default
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="dialogue_process_trace::_m416_float", level="debug")
        return default


def _m416_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="dialogue_process_trace::_m416_int", level="debug")
        return default


def _shadow_async_path(now: float | None = None) -> str:
    _t = time.localtime(float(now if now is not None else time.time()))
    return os.path.join(
        _out_dir(),
        "dialogue_process_shadow_async_{}.jsonl".format(time.strftime("%Y%m%d", _t)))


def shadow_async_path(now: float | None = None) -> str:
    """★493.416 S2：影子异步旁路当天文件路径（只读公开封装）。"""
    return _shadow_async_path(now)


def _shadow_async_row(entry: dict) -> dict:
    """★493.416 S2：旁路行显式白名单收敛（不落原文/整对象/密钥/URL，超长裁剪）。"""
    _e = entry if isinstance(entry, dict) else {}
    _ts = _m416_float(_e.get("ts"), 0.0)
    if _ts <= 0:
        _ts = time.time()
    _state = str(_e.get("state") or "").strip().lower()
    if _state not in _SHADOW_ASYNC_STATES:
        _state = "error"
    _paths: list[str] = []
    _raw_paths = _e.get("llm_paths")
    if isinstance(_raw_paths, (list, tuple)):
        for _p in list(_raw_paths)[:3]:
            if isinstance(_p, str) and _p.strip():
                _paths.append(_p[:160])
    elif isinstance(_raw_paths, str) and _raw_paths.strip():
        _paths = [_raw_paths[:160]]
    _gate_ok = _e.get("gate_ok")
    if not isinstance(_gate_ok, bool):
        _gate_ok = None
    return {
        "ts": _ts,
        "ts_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_ts))[:19],
        "correlation_id": _clip(_e.get("correlation_id"), 60),
        "state": _state,
        "elapsed_ms": _m416_float(_e.get("elapsed_ms"), 0.0),
        "deadline_s": _m416_float(_e.get("deadline_s"), 0.0),
        "local_intent": _clip(_e.get("local_intent"), 40),
        "local_conf": _m416_float(_e.get("local_conf"), 0.0),
        "llm_intent": _clip(_e.get("llm_intent"), 40),
        "llm_conf": _m416_float(_e.get("llm_conf"), 0.0),
        "llm_method": _clip(_e.get("llm_method"), 40),
        "llm_paths": _paths,
        "gate_ok": _gate_ok,
        "gate_why": _clip(_e.get("gate_why"), 32),
        "applied": False,
        "reject_reason": _clip(_e.get("reject_reason"), 64),
        "proposal_digest": _clip(_e.get("proposal_digest"), 64),
        "provider": _clip(_e.get("provider"), 64),
        "model": _clip(_e.get("model"), 64),
        "prompt_version": _clip(_e.get("prompt_version"), 64),
        "content_sha1_12": _clip(_e.get("content_sha1_12"), 12),
        "content_len": max(0, _m416_int(_e.get("content_len"), 0)),
        "schema_version": _SHADOW_ASYNC_SCHEMA_VERSION,
    }


def shadow_async_append(record: dict | None = None, **fields) -> bool:
    """★493.416 S2：追加一行影子异步旁路 JSONL（线程安全、失败只 DEBUG 不抛）。"""
    try:
        _src: dict = {}
        if isinstance(record, dict):
            _src.update(record)
        if fields:
            _src.update(fields)
        _row = _shadow_async_row(_src)
        _path = _shadow_async_path(_row.get("ts"))
        with _SHADOW_LOCK:
            try:
                from nucleus.data.write_guard import guard_write as _gw
                if not _gw(_path, explicit=bool(os.environ.get("M426_TRACE_ROOT")),
                           component="DialogueProcessTraceShadowAsync"):
                    return False
            except Exception as _e_g:
                silent_exc(_e_g, where="dialogue_process_trace::shadow_async_append:guard",
                           level="debug")
            try:
                os.makedirs(os.path.dirname(_path), exist_ok=True)
                with open(_path, "a", encoding="utf-8", newline="\n") as _f:
                    _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
            except Exception as _e_w:
                silent_exc(_e_w, where="dialogue_process_trace::shadow_async_append:write",
                           level="debug")
                return False
        return True
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::shadow_async_append", level="debug")
        return False


def shadow_async_read_day(day=None) -> list[dict]:
    """★493.416 S2：只读旁路 JSONL（逐行 json.loads，坏行跳过）。"""
    _out: list[dict] = []
    try:
        if day is None:
            _d = time.strftime("%Y%m%d", time.localtime())
        elif isinstance(day, datetime.datetime):
            _d = day.strftime("%Y%m%d")
        elif isinstance(day, datetime.date):
            _d = day.strftime("%Y%m%d")
        else:
            _d = str(day).strip().replace("-", "")[:8]
        if len(_d) != 8 or not _d.isdigit():
            return []
        _path = os.path.join(_out_dir(), "dialogue_process_shadow_async_{}.jsonl".format(_d))
        if not os.path.isfile(_path):
            return []
        with open(_path, encoding="utf-8", errors="replace") as _f:
            for _ln in _f:
                _s = _ln.strip()
                if not _s:
                    continue
                try:
                    _obj = json.loads(_s)
                except Exception as _e_j:
                    silent_exc(_e_j, where="dialogue_process_trace::shadow_async_read_day parse",
                               level="debug")
                    continue
                if isinstance(_obj, dict):
                    _out.append(_obj)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::shadow_async_read_day", level="debug")
    return _out


#: correlation_id -> 记录（有界，见 _MAX_PENDING）
_pending: dict[str, dict] = {}


def _clip(value: Any, limit: int = _MAX_TEXT) -> str:
    # ★None 必须变空串，不能变字符串 "None" —— 否则报告里会出现一堆假值，
    #   读的人分不清"没取到"和"取到的就是 None"。
    if value is None:
        return ""
    try:
        _s = value if isinstance(value, str) else str(value)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_clip", level="debug")
        return ""
    return _s[:limit]


def _list_of(value: Any, limit: int = _MAX_LIST, item_limit: int = 40) -> list:
    """把任意值收敛成「短、可序列化、有界」的列表。"""
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [_clip(value, item_limit)]
    try:
        _it = list(value)
    except TypeError as _e:
        silent_exc(_e, where="dialogue_process_trace::_list_of", level="debug")
        return [_clip(value, item_limit)]
    return [_clip(x, item_limit) for x in _it[:limit]]


def _trace_rows(value: Any, limit: int = 12, item_limit: int = 60) -> list:
    """★454刀5：plan / step_results 是**列表套字典**，不能走 `_list_of`
    （那个会把整个 dict 截成一个字符串）。这里保留结构，只截字符串值。
    """
    if value is None:
        return []
    try:
        _it = list(value)
    except TypeError as _e:
        silent_exc(_e, where="dialogue_process_trace::_trace_rows", level="debug")
        return []
    _out = []
    for _r in _it[:limit]:
        if isinstance(_r, dict):
            _out.append({str(k): (_clip(v, item_limit) if isinstance(v, str) else v)
                          for k, v in list(_r.items())[:12]})
        else:
            _out.append(_clip(_r, item_limit))
    return _out


# ★454刀5：多步执行器把 plan / step_results 暂存在线程局部，
#   finish() 与环形缓冲两处 trace 都从同一个口读，避免「只有字段没有内容」。
_M454_TLS = threading.local()
_M454_LAST: dict = {"plan": [], "step_results": []}


def set_plan(plan: list | None, step_results: list | None) -> None:
    _st = {"plan": list(plan or []), "step_results": list(step_results or [])}
    _M454_TLS.state = _st
    _M454_LAST.update(_st)


def get_plan() -> dict:
    _st = getattr(_M454_TLS, "state", None)
    return dict(_st or _M454_LAST)


def clear_plan() -> None:
    _M454_TLS.state = None
    _M454_LAST.update({"plan": [], "step_results": []})


def _sweep(now: float) -> None:
    """把超时未收口的记录以 dropped_stale 落盘（防泄漏）。"""
    _stale = [k for k, v in _pending.items() if now - float(v.get("_t0", now)) > _TTL_SEC]
    for _k in _stale:
        try:
            _finish_one(_k, stage="dropped_stale")
        except Exception as _e:
            silent_exc(_e, where="dialogue_process_trace::_sweep", level="debug")


def begin(correlation_id: str, question: str, user_name: str = "", **extra) -> None:
    """开一条对话过程记录（同一 correlation_id 重复调用以最后一次为准）。"""
    if not enabled():
        return
    try:
        _cid = str(correlation_id or "")
        if not _cid:
            return
        _now = time.time()
        if len(_pending) >= _MAX_PENDING:
            _sweep(_now)
        if len(_pending) >= _MAX_PENDING:
            # 仍满：把最旧的收口成 dropped_overflow（宁可丢最旧，不丢新的）
            _oldest = min(_pending, key=lambda k: float(_pending[k].get("_t0", _now)))
            _finish_one(_oldest, stage="dropped_overflow")
        # ★begin 必须**幂等合并**：一轮对话会被两处调用
        #   （QICA 分类落地、_route_by_intent 兜底），若第二次直接覆盖，
        #   第一次刚 stamp 进去的 intent_type/keywords/confidence 会全被抹掉。
        _exist = _pending.get(_cid)
        if isinstance(_exist, dict):
            if not _exist.get("user_question"):
                _exist["user_question"] = _clip(question)
            if not _exist.get("user_name"):
                _exist["user_name"] = _clip(user_name, 40)
            for _k, _v in (extra or {}).items():
                _exist.setdefault(str(_k), _v)
            return
        _rec = {
            "_t0": _now,
            "ts": round(_now, 3),
            "correlation_id": _cid,
            "user_question": _clip(question),
            "user_name": _clip(user_name, 40),
        }
        for _k, _v in (extra or {}).items():
            _rec[str(_k)] = _v
        _pending[_cid] = _rec
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::begin", level="debug")


def stamp(correlation_id: str, **fields) -> None:
    """给已开的记录补中间结果（记录不存在则忽略 —— 说明这一轮没经过 begin）。"""
    if not enabled():
        return
    try:
        _rec = _pending.get(str(correlation_id or ""))
        if _rec is None:
            return
        for _k, _v in (fields or {}).items():
            if _v is None:
                continue
            # ★493.412：external_unverified 只升不降（已有 True 不被 False 降级）
            if (_k == "external_unverified" and _v is False
                    and _rec.get("external_unverified") is True):
                continue
            _rec[str(_k)] = _v
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::stamp", level="debug")


_M49397_PROPOSAL_FIELDS = (
    "schema_version", "stage", "target", "correlation_id", "ts",
    "local_value_before", "proposal", "evidence_refs", "confidence",
    "external_unverified", "provider", "model", "prompt_hash",
    "applied", "reject_reason", "lesson_id",
)


def _m49397_clean(value, _depth: int = 0):
    """★493.397 R0 trace 白名单内收敛：字符串裁剪200、容器≤10、数值有限、不抛异常。"""
    try:
        if _depth > 3:
            return _clip(value, 200)
        if isinstance(value, dict):
            _out = {}
            for _k, _v in list(value.items())[:10]:
                _out[_clip(_k, 40)] = _m49397_clean(_v, _depth + 1)
            return _out
        if isinstance(value, (list, tuple)):
            return [_m49397_clean(x, _depth + 1) for x in list(value)[:10]]
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            try:
                return value if math.isfinite(float(value)) else None
            except Exception as _e_num:
                silent_exc(_e_num, where="dialogue_process_trace::_m49397_clean.num", level="debug")
                return None
        return _clip(value, 200)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_m49397_clean", level="debug")
        return None


def _m49397_sanitize_proposal(value):
    """★493.397 R0：仅保留契约 16 字段；非 dict/非法返回 None，不抛异常。"""
    if not isinstance(value, dict):
        return None
    try:
        _out = {}
        _str_limits = {
            "schema_version": 32, "stage": 32, "target": 40,
            "correlation_id": 80, "provider": 80, "model": 80,
            "prompt_hash": 64, "reject_reason": 64, "lesson_id": 64,
        }
        for _k in _M49397_PROPOSAL_FIELDS:
            if _k == "ts":
                _v = value.get(_k)
                _out[_k] = (_v if isinstance(_v, (int, float))
                            and not isinstance(_v, bool)
                            and math.isfinite(float(_v)) else None)
            elif _k == "confidence":
                _v = value.get("confidence")
                _out[_k] = (_v if isinstance(_v, (int, float))
                            and not isinstance(_v, bool)
                            and math.isfinite(float(_v)) else None)
            elif _k in ("external_unverified", "applied"):
                _v = value.get(_k)
                _out[_k] = _v if isinstance(_v, bool) else None
            elif _k in _str_limits:
                _out[_k] = _clip(value.get(_k), _str_limits[_k])
            elif _k == "local_value_before":
                _v = value.get(_k)
                _out[_k] = _m49397_clean(_v) if isinstance(_v, dict) else None
            elif _k == "proposal":
                _v = value.get(_k)
                _out[_k] = _m49397_clean(_v) if isinstance(_v, dict) else None
            elif _k == "evidence_refs":
                _v = value.get(_k)
                _out[_k] = _m49397_clean(_v) if isinstance(_v, list) else []
            else:
                _out[_k] = _m49397_clean(value.get(_k))
        return _out
    except Exception as _e_p:
        silent_exc(_e_p, where="dialogue_process_trace::_m49397_sanitize_proposal", level="debug")
        return None


def _m49401_reason_item(item):
    """仲裁 reason 单项 ≤100；rejected 单项 ≤100。"""
    if isinstance(item, dict):
        _txt = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        return _txt[:100]
    return _clip(item, 100)


def _m49401_sanitize_arbitration(value):
    """★493.403 WP-A：arbitration 完整输出白名单收敛；非法返回 None，不抛。"""
    if not isinstance(value, dict):
        return None
    try:
        _reasons = value.get("reasons")
        _rej = value.get("rejected_candidates")
        if not isinstance(_reasons, list) or not isinstance(_rej, list):
            return None
        return {
            "schema_version": _clip(value.get("schema_version"), 40),
            "would_handler": _clip(value.get("would_handler"), 64),
            "handled_by": _clip(value.get("handled_by"), 64),
            "shadow": bool(value.get("shadow")) if isinstance(value.get("shadow"), bool) else None,
            "reasons": [_m49401_reason_item(x) for x in _reasons[:8]],
            "rejected_candidates": [_clip(x, 100) for x in _rej[:8]],
        }
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_m49401_sanitize_arbitration", level="debug")
        return None


def _m49401_sanitize_dialog_digest(value):
    """★493.403 WP-A：dialogue_state_digest 摘要收敛（answer_preview≤80，无全文）。"""
    if not isinstance(value, dict):
        return None
    try:
        _lt = value.get("last_turn")
        _lt_out = None
        if isinstance(_lt, dict):
            _lt_out = {
                "question": _clip(_lt.get("question"), 120),
                "answer_preview": _clip(_lt.get("answer_preview"), 80),
                "finished": bool(_lt.get("finished")) if isinstance(_lt.get("finished"), bool) else None,
                "method": _clip(_lt.get("method"), 64),
                "answer_source": (_lt.get("answer_source")
                                  if _lt.get("answer_source") in ("local", "external_correction", "external_generation")
                                  else None),
            }
            if isinstance(_lt.get("completed_at"), (int, float)) and not isinstance(_lt.get("completed_at"), bool):
                _lt_out["completed_at"] = float(_lt["completed_at"])
            if _lt.get("cid"):
                _lt_out["cid"] = _clip(_lt.get("cid"), 80)
        _if = value.get("in_flight")
        _if_out = None
        if isinstance(_if, dict):
            _if_out = {"cid": _clip(_if.get("cid"), 80),
                       "since": (float(_if["since"])
                                 if isinstance(_if.get("since"), (int, float))
                                 and not isinstance(_if.get("since"), bool) else 0.0)}
        _fresh = value.get("state_freshness_ms")
        return {
            "schema_version": _clip(value.get("schema_version"), 40),
            "cid": _clip(value.get("cid"), 80),
            "state_freshness_ms": (float(_fresh) if isinstance(_fresh, (int, float))
                                   and not isinstance(_fresh, bool) and math.isfinite(float(_fresh)) else None),
            "stale": bool(value.get("stale")),
            "answer_preview": _clip(value.get("answer_preview"), 80),
            "last_turn": _lt_out,
            "in_flight": _if_out,
            "queued_count": (int(value.get("queued_count"))
                             if isinstance(value.get("queued_count"), int)
                             and not isinstance(value.get("queued_count"), bool)
                             and 0 <= int(value.get("queued_count")) <= 5 else 0),
            "pending_refs": [_clip(x, 80) for x in (value.get("pending_refs") or [])[:3]]
                            if isinstance(value.get("pending_refs"), list) else [],
            "last_evidence_ids": [_clip(x, 80) for x in (value.get("last_evidence_ids") or [])[:5]]
                                 if isinstance(value.get("last_evidence_ids"), list) else [],
            "last_error": _clip(value.get("last_error"), 200) if value.get("last_error") else None,
        }
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_m49401_sanitize_dialog_digest", level="debug")
        return None


_M49411_FINAL_SOURCES = ("local", "external_correction", "external_generation")


def _m49411_str_list(value, limit: int = 5, item_limit: int = 160) -> list:
    if not isinstance(value, (list, tuple)):
        return []
    _out = []
    for _x in value:
        if not isinstance(_x, str):
            continue
        _out.append(_x[:item_limit])
        if len(_out) >= limit:
            break
    return _out


def build_final_answer_fields(payload=None, ctx=None, record=None) -> dict:
    """★493.411：终答字段纯函数派生（不依赖 dialogue_state_view.answer_source_of）。"""
    try:
        _sources = [x for x in (payload, ctx, record) if isinstance(x, dict)]
        _src_val = None
        for _s in _sources:
            _v = _s.get("final_answer_source")
            if isinstance(_v, str) and _v in _M49411_FINAL_SOURCES:
                _src_val = _v
                break
        _llm_applied = any(_s.get("llm_applied") is True for _s in _sources)
        _ext_corr = any(_s.get("external_correction") is True for _s in _sources)
        if _src_val is None:
            _src_val = "external_correction" if (_llm_applied or _ext_corr) else "local"
        _ev = []
        _ev_found = False
        for _s in _sources:
            for _fk in ("final_answer_evidence_list", "evidence_list", "evidence_ids"):
                _v = _s.get(_fk)
                if isinstance(_v, (list, tuple)) and len(_v) > 0:
                    _cand = _m49411_str_list(_v, 5, 160)
                    if _cand:
                        _ev = _cand
                        _ev_found = True
                        break
            if _ev_found:
                break
        _props = []
        _prop_explicit = False
        for _s in _sources:
            if "applied_proposals" in _s and isinstance(_s.get("applied_proposals"), (list, tuple)):
                _props = _m49411_str_list(_s.get("applied_proposals"), 5, 120)
                _prop_explicit = True
                break
        if not _prop_explicit and _llm_applied:
            for _s in _sources:
                _lp = _s.get("llm_proposal")
                if isinstance(_lp, dict):
                    _item = _lp.get("lesson_id")
                    if not isinstance(_item, str) or not _item.strip():
                        _stage = _lp.get("stage")
                        _target = _lp.get("target")
                        _item = (f"semantic_correction:"
                                 f"{_stage if isinstance(_stage, str) and _stage else '-'}:"
                                 f"{_target if isinstance(_target, str) and _target else '-'}")
                    _props = [_item[:120]]
                    break
        _ext_unv = bool(
            any(_s.get("external_unverified") is True for _s in _sources)
            or _src_val == "external_correction" or _llm_applied)
        return {
            "final_answer_source": _src_val,
            "final_answer_evidence_list": _ev,
            "applied_proposals": _props,
            "external_unverified": _ext_unv,
        }
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::build_final_answer_fields", level="debug")
        return {"final_answer_source": "local", "final_answer_evidence_list": [],
                "applied_proposals": [], "external_unverified": False}


def _sanitize(rec: dict) -> dict:
    """按白名单收敛类型与长度，保证一行一条、可 JSON 序列化。"""
    _out = {
        "ts": rec.get("ts"),
        "ts_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(rec.get("ts") or 0))),
        "correlation_id": _clip(rec.get("correlation_id"), 60),
        "stage": _clip(rec.get("stage") or "finished", 24),
        # ★493.420 A158：Web 测试身份/会话元数据（默认空串 / False / os.getpid()）
        "source": _clip(rec.get("source"), 40),
        "session_id": _clip(rec.get("session_id"), 80),
        "message_id": _clip(rec.get("message_id"), 64),
        "actor_role": _clip(rec.get("actor_role"), 32),
        "is_test": (rec.get("is_test") if isinstance(rec.get("is_test"), bool) else False),
        "pid": (rec.get("pid") if isinstance(rec.get("pid"), int)
                and not isinstance(rec.get("pid"), bool) else os.getpid()),
        "user_question": _clip(rec.get("user_question")),
        "user_name": _clip(rec.get("user_name"), 40),
        "intent": _clip(rec.get("intent"), 40),
        "intent_type": _clip(rec.get("intent_type"), 40),
        "intent_confidence": rec.get("intent_confidence"),
        "keywords": _list_of(rec.get("keywords")),
        "knowledge_paths": _list_of(rec.get("knowledge_paths")),
        "suggested_method": _clip(rec.get("suggested_method"), 40),
        "strategy_method": _clip(rec.get("strategy_method"), 40),
        "reasoning_preference": _clip(rec.get("reasoning_preference"), 40),
        "emotion": _clip(rec.get("emotion"), 40),
        "interest_changes": _list_of(rec.get("interest_changes"), 5),
        "experience_hits": _list_of(rec.get("experience_hits"), 5, 60),
        "channel_candidates": _list_of(rec.get("channel_candidates"), 8, 32),
        "channel_selected": _clip(rec.get("channel_selected"), 40) or None,
        "channel_reason": _clip(rec.get("channel_reason"), 120),
        "method": _clip(rec.get("method"), 40),
        "answer_preview": _clip(rec.get("answer_preview"), 120),
        # ★452刀2：finish() 传进来的步数/证据数/寒暄标记。
        #   `_sanitize` 是**显式白名单**，不加这三行的话 finish(step_count=…)
        #   会被静默丢掉 —— 这是本刀最容易漏的地方。
        "step_count": rec.get("step_count"),
        "evidence_count": rec.get("evidence_count"),
        "is_chitchat": bool(rec.get("is_chitchat") or False),
        # ★454刀5：显式白名单必须登记这两个字段，否则 finish(plan=…)
        #   会被静默丢掉（452 批同型坑）。只存摘要，不存用户原文。
        "plan": _trace_rows(rec.get("plan")),
        "step_results": _trace_rows(rec.get("step_results")),
        # ★456刀3/刀4：意图 handler 影子（只记录，不执行）。
        #   `_sanitize` 是**显式白名单** —— 不在这里登记，stamp() 传进来会被静默丢掉
        #   （452/454 同型坑已经栽过两次）。
        "qica_intent_type": _clip(rec.get("qica_intent_type"), 40) or None,
        "would_handler": _clip(rec.get("would_handler"), 40) or None,
        "code_evidence_count": rec.get("code_evidence_count"),
        "reason": _clip(rec.get("reason"), 120) or None,
        "handled_by": _clip(rec.get("handled_by"), 40) or None,
        "latency_ms": rec.get("latency_ms"),
        "error": _clip(rec.get("error"), 120) or None,
        # ★493.391 MVP-1：语义意图底座 10 个影子决策字段（显式白名单登记，不改旧字段）
        "semantic_mapping_version": _clip(rec.get("semantic_mapping_version"), 32) or None,
        "qica_intent_raw": _clip(rec.get("qica_intent_raw"), 40),
        "qica_intent_mapped": _clip(rec.get("qica_intent_mapped"), 40),
        "mapping_fallback": (rec.get("mapping_fallback")
                             if isinstance(rec.get("mapping_fallback"), bool) else None),
        "reject_shadow": (rec.get("reject_shadow")
                          if isinstance(rec.get("reject_shadow"), bool) else None),
        "reject_reasons": _list_of(rec.get("reject_reasons"), limit=4),
        "llm_used": (rec.get("llm_used") if isinstance(rec.get("llm_used"), bool) else None),
        "llm_gate_reason": _clip(rec.get("llm_gate_reason") or "not_called", 32) or "not_called",
        "llm_shadow_intent": _clip(rec.get("llm_shadow_intent"), 40),
        "self_index_path": _clip(rec.get("self_index_path"), 32),
        # ★493.397 R0：语义 ALL 影子提案 4 字段（显式白名单，防静默丢弃）
        "qica_intent_raw_before_llm": _clip(rec.get("qica_intent_raw_before_llm"), 40),
        "llm_proposal": _m49397_sanitize_proposal(rec.get("llm_proposal")),
        "llm_applied": (rec.get("llm_applied")
                        if isinstance(rec.get("llm_applied"), bool) else None),
        "llm_reject_reason": _clip(rec.get("llm_reject_reason"), 64),
        # ★493.411 WP-C3C：终答 4 字段（不破坏既有读取方；无值→None/[]）
        "final_answer_source": (rec.get("final_answer_source")
                                if rec.get("final_answer_source") in _M49411_FINAL_SOURCES
                                else None),
        "final_answer_evidence_list": (
            _m49411_str_list(rec.get("final_answer_evidence_list"), 5, 160)
            if rec.get("final_answer_evidence_list") is not None else None),
        "applied_proposals": (
            _m49411_str_list(rec.get("applied_proposals"), 5, 120)
            if rec.get("applied_proposals") is not None else None),
        "external_unverified": (rec.get("external_unverified")
                                if isinstance(rec.get("external_unverified"), bool)
                                else None),
    }
    if rec.get("proposal_consume_gate") is not None:
        _out["proposal_consume_gate"] = _clip(rec.get("proposal_consume_gate"), 64)
    # ★493.435 A164：诚实四元组只读埋点（仅开关开且调用方传入时出现；关时零新增 key）
    if "would_rewrite" in rec and isinstance(rec.get("would_rewrite"), bool):
        _out["would_rewrite"] = rec.get("would_rewrite")
    if "honest_reason" in rec and isinstance(rec.get("honest_reason"), str) \
            and rec.get("honest_reason").strip():
        _out["honest_reason"] = _clip(rec.get("honest_reason"), 80)
    # ★493.462 A164 G2-WP3：低证据影子标记（仅 True 时登记；旧记录零新增 key）
    if rec.get("would_evidence_gap") is True:
        _out["would_evidence_gap"] = True
    # ★493.436 A164 WP-1：frame_id/frame_missing 仅在有值时登记（关/无值零新增 key）
    if "frame_id" in rec and isinstance(rec.get("frame_id"), str) and rec.get("frame_id").strip():
        _out["frame_id"] = _clip(rec.get("frame_id"), 64)
    if rec.get("frame_missing") is True:
        _out["frame_missing"] = True
    # ★493.437 A164 WP-2：动作分派只读对账字段（仅 action_status 存在时登记；关时零新增 key）
    if isinstance(rec.get("action_status"), str) and rec.get("action_status").strip():
        _out["action_status"] = _clip(rec.get("action_status"), 24)
        if isinstance(rec.get("plan_id"), str) and rec.get("plan_id").strip():
            _out["plan_id"] = _clip(rec.get("plan_id"), 64)
        if isinstance(rec.get("provider"), str) and rec.get("provider").strip():
            _out["provider"] = _clip(rec.get("provider"), 80)
        if isinstance(rec.get("evidence_ids"), list):
            _out["evidence_ids"] = _list_of(rec.get("evidence_ids"), 10, 80)
        if rec.get("intent_method_mismatch") is True:
            _out["intent_method_mismatch"] = True
        if isinstance(rec.get("action_anomaly"), str) and rec.get("action_anomaly").strip():
            _out["action_anomaly"] = _clip(rec.get("action_anomaly"), 80)
    # ★493.451 A164 WP-2：证据置信度回填字段（仅回填 changed 时 stamp；关时零新增 key）
    if "evidence_confidence" in rec and rec.get("evidence_confidence") is not None:
        _out["evidence_confidence"] = rec.get("evidence_confidence")
    if "execution_confidence" in rec and rec.get("execution_confidence") is not None:
        _out["execution_confidence"] = rec.get("execution_confidence")
    # ★493.403 WP-A：四影子字段仅在有值时登记（全关/无值 trace 与现状一致，不出现 key）
    _m49401_errs = []
    for _k in ("semantic_frame_digest", "capability_plan_digest"):
        if _k in rec and rec.get(_k) is not None:
            _v = rec.get(_k)
            if isinstance(_v, str) and _v.strip():
                _out[_k] = _v[:200]
            else:
                _m49401_errs.append(f"{_k}:invalid_type")
    if "dialogue_state_digest" in rec and rec.get("dialogue_state_digest") is not None:
        _dv = _m49401_sanitize_dialog_digest(rec.get("dialogue_state_digest"))
        if _dv is None:
            _m49401_errs.append("dialogue_state_digest:invalid_type")
        else:
            _out["dialogue_state_digest"] = _dv
    if "arbitration" in rec and rec.get("arbitration") is not None:
        _av = _m49401_sanitize_arbitration(rec.get("arbitration"))
        if _av is None:
            _m49401_errs.append("arbitration:invalid_type")
        else:
            _out["arbitration"] = _av
    if rec.get("shadow_error") not in (None, "") and not isinstance(rec.get("shadow_error"), str):
        _m49401_errs.append("shadow_error:invalid_type")
    elif isinstance(rec.get("shadow_error"), str) and rec.get("shadow_error").strip():
        _m49401_errs.append(rec.get("shadow_error")[:200])
    if _m49401_errs:
        _out["shadow_error"] = _clip(";".join(_m49401_errs), 200)
    return _out


def _finish_one(correlation_id: str, stage: str = "finished", **fields) -> dict | None:
    """内部收口：写一行 + 从 pending 移除。"""
    _rec = _pending.pop(str(correlation_id or ""), None)
    if _rec is None:
        return None
    for _k, _v in (fields or {}).items():
        if _v is not None:
            _rec[str(_k)] = _v
    # ★454刀5：多步执行器写的 plan/step_results 自动补进本行
    _m454_state = get_plan()
    if _m454_state.get("plan") or _m454_state.get("step_results"):
        _rec.setdefault("plan", _m454_state.get("plan"))
        _rec.setdefault("step_results", _m454_state.get("step_results"))
    # ★491-5：step_count 缺失时从 step_results 推导；两者都空保持 None + reason，
    #   绝不填假 0（沿用 452 批「不填假 0」纪律）。关开关时整段不执行。
    if bool(_cfg("ENABLE_M491_TRACE_STEP_COUNT", True)):
        if _rec.get("step_count") is None:
            _steps = _rec.get("step_results")
            if isinstance(_steps, list) and _steps:
                _rec["step_count"] = len(_steps)
        if _rec.get("step_count") is None and not _rec.get("step_results"):
            _rec.setdefault("reason", "no_multi_step")
    # 端到端耗时：调用方没给就从开记录那一刻算（内层推理耗时只是其中一段）
    if _rec.get("latency_ms") is None and _rec.get("_t0"):
        try:
            _rec["latency_ms"] = round((time.time() - float(_rec["_t0"])) * 1000, 1)
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="dialogue_process_trace::_finish_one:latency", level="debug")
    _rec["stage"] = stage
    # ★493.411 WP-C3C：终答字段派生（合并 rec+kw 后；显式字段优先保留；开关 False 不派生）
    if bool(_cfg("ENABLE_M49411_TRACE_FINAL_FIELDS", True)):
        try:
            _ff49411 = build_final_answer_fields(record=_rec)
            for _fk49411 in ("final_answer_source", "final_answer_evidence_list",
                             "applied_proposals", "external_unverified"):
                if _rec.get(_fk49411) is None:
                    _rec[_fk49411] = _ff49411.get(_fk49411)
            # ★493.412：派生 True 必须升为 True（不得被已有 False 降级/阻挡）
            if (_ff49411.get("external_unverified") is True
                    and _rec.get("external_unverified") is not True):
                _rec["external_unverified"] = True
        except Exception as _e49411f:
            silent_exc(_e49411f, where="dialogue_process_trace::_finish_one.final_fields",
                       level="debug")
    # ★493.437 A164 WP-2：动作分派观察存在时，实际 method≠建议 method 记意图方法不一致（不静默）
    if _rec.get("action_status") is not None:
        _sug437 = _clip(_rec.get("suggested_method"), 64).strip()
        _act437 = _clip(_rec.get("method"), 64).strip()
        if _sug437 and _act437 and _sug437 != _act437:
            _rec["intent_method_mismatch"] = True
            if not _rec.get("action_anomaly"):
                _rec["action_anomaly"] = "intent_method_mismatch"
    _row = _sanitize(_rec)
    _path = out_path(_rec.get("ts"))
    try:
        from nucleus.data.write_guard import guard_write as _gw
        if not _gw(_path, explicit=bool(os.environ.get("M426_TRACE_ROOT")),
                   component="DialogueProcessTrace"):
            return _row
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_finish_one:guard", level="debug")
    try:
        os.makedirs(os.path.dirname(_path), exist_ok=True)
        with open(_path, "a", encoding="utf-8", newline="\n") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_finish_one:write", level="debug")
        _module_logger.debug("[426刀5] 对话过程落盘失败: %s", _e)
    return _row


def finish(correlation_id: str, **fields) -> dict | None:
    """收口并落盘一行。返回落盘的内容（供单测/活体自检），失败返回 None。

    ★452刀2：支持 `step_count` / `evidence_count` / `is_chitchat` 三个新字段
      （已在 `_sanitize` 白名单里登记）。不传 ⇒ 落 None / False，**不填假 0**。
    """
    if not enabled():
        return None
    try:
        return _finish_one(correlation_id, stage="finished", **fields)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::finish", level="debug")
        return None


def finish_pending(correlation_id: str, **fields) -> dict | None:
    """★493.420 A158：仅当 cid 仍 pending 时收口（已 finish 返回 None，不双写）。

    已有入口 source（如 web_chat）不被后续 reply source 覆盖，保留通道口径。
    """
    _cid = str(correlation_id or "")
    if not _cid:
        return None
    try:
        _rec = _pending.get(_cid)
        if not isinstance(_rec, dict):
            return None
        _f = dict(fields or {})
        if "source" in _f and _rec.get("source"):
            _f.pop("source", None)
        return finish(_cid, **_f)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::finish_pending", level="debug")
        return None


def stats() -> dict:
    """只读自检：pending 条数、今天写了几行、开关状态。

    ★491-5：开关开时多读一遍当天 jsonl，统计 step_count 空值占比与非空条数。
    """
    _path = out_path()
    _n = 0
    try:
        if os.path.exists(_path):
            with open(_path, "r", encoding="utf-8", errors="ignore") as _f:
                for _ in _f:
                    if _.strip():
                        _n += 1
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::stats", level="debug")
    _out = {"enabled": enabled(), "pending": len(_pending),
            "path": _path, "lines": _n}
    if bool(_cfg("ENABLE_M491_TRACE_STEP_COUNT", True)):
        _none = 0
        _nonzero = 0
        try:
            if os.path.exists(_path):
                with open(_path, "r", encoding="utf-8", errors="ignore") as _f:
                    for _line in _f:
                        if not _line.strip():
                            continue
                        try:
                            _sc = json.loads(_line).get("step_count")
                        except Exception as _e_row:
                            silent_exc(_e_row, where="dialogue_process_trace::stats:row",
                                       level="debug")
                            _sc = None
                        if _sc is None:
                            _none += 1
                        else:
                            _nonzero += 1
        except Exception as _e:
            silent_exc(_e, where="dialogue_process_trace::stats:491", level="debug")
        _out["step_count_none_ratio"] = round(_none / _n, 4) if _n else 0.0
        _out["step_count_nonzero"] = _nonzero
    return _out


def _retention_days() -> int:
    """留存天数 ← `config.DIALOGUE_TRACE_RETENTION_DAYS`（默认 30）。

    非法值（bool/非 int/<=0）一律返回 0 = **不清理**。方向很关键：
    配置写坏时宁可让文件攒着，也不能把不该删的删掉（不可逆）。
    """
    try:
        import config
        _v = getattr(config, "DIALOGUE_TRACE_RETENTION_DAYS", 30)
        if isinstance(_v, bool) or not isinstance(_v, int) or _v <= 0:
            return 0
        return int(_v)
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::_retention_days", level="debug")
        return 0


_DAY_NAME_PREFIXES = (
    "dialogue_process_shadow_async_",
    "dialogue_process_",
)


def _day_of_name(fn: str):
    """从 `dialogue_process[_shadow_async]_YYYYMMDD.jsonl` 取日期；取不到返回 None。

    ★493.416 S2：前缀元组（长前缀优先），让 sweep_old 也能清理影子异步旁路
    （保留期与主 trace 同口径）；不改变主 trace 文件命名/清理结果。
    """
    _p = None
    for _pref in _DAY_NAME_PREFIXES:
        if fn.startswith(_pref):
            _p = _pref
            break
    if _p is None or not fn.endswith(".jsonl"):
        return None
    _s = fn[len(_p):-len(".jsonl")]
    if len(_s) != 8 or not _s.isdigit():
        return None
    try:
        return datetime.date(int(_s[0:4]), int(_s[4:6]), int(_s[6:8]))
    except ValueError as _e:
        silent_exc(_e, where="dialogue_process_trace::_day_of_name", level="debug")
        return None


def sweep_old(days: int | None = None, dry_run: bool = False,
              now: float | None = None) -> dict:
    """★★431刀4：删掉 `days` 天前的整份对话落盘文件（**默认 30 天**）。

    判据：文件名里的日期 `< 今日 - days`。今日与 `days` 天前都保留
    （「30 天滚动」=留最近 30 天），`days=30` 时第 31 天的那份才删。

    Returns:
        ``{"enabled","days","scanned","removed","freed_bytes","files","kept",
           "dry_run","failed","reason"}``

    ★永不抛异常：清理是夜间链的搭车项，炸了也只少清一次。
    ★失败可重试：本函数无「今天已清」内存标记，失败下次调用照常再试
      （对齐 `call_recorder._rotate` 的 371A5 教训）。
    """
    _d = _retention_days() if days is None else int(days)
    _out = {"enabled": enabled(), "days": _d, "scanned": 0, "removed": 0,
            "freed_bytes": 0, "files": [], "kept": 0, "dry_run": bool(dry_run),
            "failed": 0, "reason": ""}
    if not _out["enabled"]:
        _out["reason"] = "trace_disabled"
        return _out
    if _d <= 0:
        _out["reason"] = "retention_days_invalid"
        return _out
    try:
        _dir = _out_dir()
        if not os.path.isdir(_dir):
            _out["reason"] = "no_dir"
            return _out
        # ★DTZ012 是有意屏蔽的：这里**要的就是本地日期** —— 落盘文件按本地
        #   日期切分（`dialogue_process_YYYYMMDD.jsonl`），用 UTC 会差一天。
        _today = datetime.date.fromtimestamp(  # noqa: DTZ012
            float(now if now is not None else time.time()))
        _cutoff = _today - datetime.timedelta(days=_d)
        for _fn in sorted(os.listdir(_dir)):
            _day = _day_of_name(_fn)
            if _day is None:
                continue
            _out["scanned"] += 1
            if _day >= _cutoff:
                _out["kept"] += 1
                continue
            _fp = os.path.join(_dir, _fn)
            try:
                _sz = os.path.getsize(_fp)
            except OSError as _se:
                silent_exc(_se, where="dialogue_process_trace::sweep_old stat",
                           level="debug")
                _sz = 0
            if dry_run:
                _out["files"].append({"name": _fn, "day": str(_day), "bytes": _sz})
                _out["removed"] += 1
                _out["freed_bytes"] += _sz
                continue
            try:
                os.remove(_fp)
            except OSError as _re:
                # 单个文件删不掉不足以让整轮失败，但要计数出声（下次再来）
                _out["failed"] += 1
                silent_exc(_re, where="dialogue_process_trace::sweep_old remove",
                           level="warning")
                continue
            _out["files"].append({"name": _fn, "day": str(_day), "bytes": _sz})
            _out["removed"] += 1
            _out["freed_bytes"] += _sz
        _out["reason"] = "ok"
        if _out["removed"]:
            _module_logger.info(
                "[431刀4] 对话落盘清理%s：删 %d 个文件，释放 %.2f MB "
                "(留存 %d 天，截止 %s，扫描 %d 份，清单=%s)",
                "(演练)" if dry_run else "", _out["removed"],
                _out["freed_bytes"] / 1048576.0, _d, _cutoff, _out["scanned"],
                ",".join(x["name"] for x in _out["files"]))
        else:
            _module_logger.info(
                "[431刀4] 对话落盘清理%s：无过期文件（留存 %d 天，截止 %s，"
                "扫描 %d 份，保留 %d 份）",
                "(演练)" if dry_run else "", _d, _cutoff, _out["scanned"],
                _out["kept"])
        if _out["failed"]:
            _module_logger.warning(
                "[431刀4] 对话落盘清理有 %d 个过期文件未能删除（下次重试）",
                _out["failed"])
    except Exception as _e:
        silent_exc(_e, where="dialogue_process_trace::sweep_old", level="warning")
        _out["reason"] = f"error:{type(_e).__name__}"
    return _out


def version() -> str:
    return "431.1"
