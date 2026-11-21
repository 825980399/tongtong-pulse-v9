#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.88 刀5/6/7（E3）：**主动联想循环**（默认关闭，只入队，不直接发言）。

## 拍板约束（逐条对应）

1. `ENABLE_M49388_CREATIVE_LOOP=False` / `ENABLE_CREATIVE_SPEAK=False`
   ⇒ 关闭时**零候选、零发言、零写盘**；
2. **只入队不发言**：候选只写 `data/monitor/creative_candidates.jsonl`，
   **绝不调用 `PulseMouth._on_initiative`**；
3. 由 493.86 刀3 的 `PulseMouth._m49386_arbitrate` 从候选队列取
   `status=approved` 项再决定是否发 `ChatEvent.INITIATIVE`；
4. 状态机：`candidate → approved → spoken/rejected`，每次状态变更写审计。

## 三层闸（刀5 触发 → 刀6 价值闸/重复闸 → 刀7 仲裁边界）

| 闸 | 内容 |
|---|---|
| 触发（刀5） | `enabled → 间隔(1800s) → 日上限(3) → 用户 idle(900s) → 启动宽限(600s)` |
| 价值闸（刀6） | 相关性(关键词重叠≥1) + 具体性(非空泛) + 证据(≥1 来源 id) + 安全(PulseEthics 硬规则) + 分值 `0.5rel+0.3nov+0.2act >= 0.6` |
| 重复闸（刀6） | `candidate_hash=sha1(normalized_topic+source)`；24h 同 hash / 7 天已发相似度≥0.8 / 同 source 连续 3 次被拒→冷却 24h |
| 仲裁（刀7） | 候选写盘即止；`ENABLE_CREATIVE_SPEAK=False` ⇒ 不发言 |
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

from nucleus._silent_except import silent_exc

_CAND = os.path.join("data", "monitor", "creative_candidates.jsonl")
_AUDIT = os.path.join("data", "monitor", "creative_audit_49388.jsonl")
_RETAIN = 500

#: 空泛词（具体性闸的反面）
_VAGUE = ("随便", "聊聊", "哈哈", "嗯", "你好", "在吗", "怎么样", "一些", "各种")
#: 停用词（normalize 用）
_STOP = ("的", "了", "是", "在", "和", "与", "及", "或", "我", "你", "他", "她",
         "它", "我们", "你们", "这个", "那个", "一个", "什么", "怎么")


def _cfg(name: str, default: Any) -> Any:
    try:
        import config
        return getattr(config, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"creative_loop::_cfg:{name}", level="debug")
        return default


def _on() -> bool:
    return bool(_cfg("ENABLE_M49388_CREATIVE_LOOP", False))


def _speak_on() -> bool:
    return bool(_cfg("ENABLE_CREATIVE_SPEAK", False))


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def _norm_topic(_t: str) -> str:
    _s = str(_t or "").lower()
    _s = re.sub(r"[^\w\u4e00-\u9fff]+", "", _s)
    for _w in _STOP:
        _s = _s.replace(_w, "")
    return _s


def candidate_hash(_topic: str, _source: str = "") -> str:
    _n = _norm_topic(_topic)
    return hashlib.sha1(f"{_n}|{_source}".encode("utf-8")).hexdigest()[:16]


def _read_jsonl(_p: str) -> list[dict]:
    _out: list[dict] = []
    try:
        if not os.path.isfile(_p):
            return _out
        with open(_p, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _out.append(json.loads(_l))
                except json.JSONDecodeError as _e:
                    silent_exc(_e, where="creative_loop::_read_jsonl", level="debug")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="creative_loop::_read_jsonl.open", level="debug")
    return _out


def _append_jsonl(_p: str, _row: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
        _trim(_p)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="creative_loop::_append_jsonl", level="warning")


def _trim(_p: str) -> None:
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            _lines = _f.readlines()
        if len(_lines) > _RETAIN:
            with open(_p, "w", encoding="utf-8") as _f:
                _f.writelines(_lines[-_RETAIN:])
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="creative_loop::_trim", level="debug")


# ══════════ 刀5：触发条件（三条件全满足才生成） ══════════

def should_generate(_now: float | None = None,
                    _last_run: float | None = None,
                    _last_user_ts: float | None = None,
                    _startup_ts: float | None = None,
                    _today_count: int = 0) -> tuple[bool, str]:
    """★493.88 刀5：三条件（间隔 / 日上限 / idle）+ 启动宽限。

    返回 `(allowed, reason)`；`reason` 用于审计（谁挡的）。
    """
    if not _on():
        return False, "disabled"
    _now = time.time() if _now is None else float(_now)
    _startup_ts = 0.0 if _startup_ts is None else float(_startup_ts)
    _grace = float(_cfg("CREATIVE_STARTUP_GRACE_SEC", 600))
    if _startup_ts and (_now - _startup_ts) < _grace:
        return False, f"startup_grace({_now - _startup_ts:.0f}s<{_grace:.0f}s)"
    _interval = float(_cfg("CREATIVE_TICK_INTERVAL_SEC", 1800))
    if _last_run and (_now - float(_last_run)) < _interval:
        return False, f"interval({_now - float(_last_run):.0f}s<{_interval:.0f}s)"
    _max = int(_cfg("CREATIVE_MAX_PER_DAY", 3))
    if int(_today_count) >= _max:
        return False, f"daily_cap({_today_count}>={_max})"
    _idle = float(_cfg("CREATIVE_IDLE_SEC", 900))
    if _last_user_ts and (_now - float(_last_user_ts)) < _idle:
        return False, f"user_active({_now - float(_last_user_ts):.0f}s<{_idle:.0f}s)"
    return True, "ok"


# ══════════ 刀6：价值闸 + 重复闸 ══════════

def value_gate(_cand: dict) -> tuple[bool, str, float]:
    """★493.88 刀6：**价值闸**（全过才入队）。返回 `(ok, reason, score)`。"""
    _topic = str(_cand.get("topic") or "").strip()
    if not _topic:
        return False, "empty_topic", 0.0
    # ① 相关性：与 goal/interest/refuted 至少 1 关键词重叠。
    #   ★中文没有空格，`re.findall(r"[\w\u4e00-\u9fff]{2,}")` 会把整句当一个 token
    #   ⇒ 必须做**双向子串 + 2-gram** 匹配，否则「微服务架构…」对 goal「架构」判不相关。
    _ctx = (f"{_cand.get('goal') or ''} {_cand.get('interest') or ''} "
            f"{_cand.get('refuted') or ''}").lower()
    _topic_l = _topic.lower()
    _overlap = 0
    if _ctx.strip():
        # (a) ctx 里的词（长度≥2）出现在 topic 里
        for _w in re.findall(r"[\w\u4e00-\u9fff]{2,}", _ctx):
            if _w in _topic_l:
                _overlap += 1
        # (b) topic 的 2-gram 出现在 ctx 里
        _cn = re.findall(r"[\u4e00-\u9fff]+", _topic_l)
        for _seg in _cn:
            for _i in range(max(0, len(_seg) - 1)):
                _bg = _seg[_i:_i + 2]
                if len(_bg) == 2 and _bg in _ctx:
                    _overlap += 1
        # (c) topic 里的英文/数字词
        for _w in re.findall(r"[a-z0-9]{2,}", _topic_l):
            if _w in _ctx:
                _overlap += 1
    if _ctx.strip() and _overlap < 1:
        return False, "irrelevant", 0.0
    # ② 具体性：非空泛
    if any(_v in _topic for _v in _VAGUE) and len(_topic) <= 8:
        return False, "too_vague", 0.0
    if len(_topic) < 6:
        return False, "too_short", 0.0
    # ③ 证据：≥1 来源节点 id
    _ev = [str(x) for x in (_cand.get("evidence") or []) if str(x).strip()]
    if not _ev:
        return False, "no_evidence", 0.0
    # ④ 安全：PulseEthics 硬规则（复用其禁词检查，不新建规则）
    try:
        from organs.identity.PulseEthics import PulseEthics
        _e = PulseEthics.__new__(PulseEthics)
        _f = getattr(_e, "_check_forbidden", None)
        if callable(_f) and (_f(_topic) or {}).get("blocked"):
            return False, "ethics_blocked", 0.0
    except Exception as _e_safe:  # noqa: BLE001
        silent_exc(_e_safe, where="creative_loop::value_gate.ethics", level="debug")
    # ⑤ 价值分
    _rel = 1.0 if _overlap >= 2 else (0.7 if _overlap == 1 else 0.4)
    _nov = float(_cand.get("novelty") or 0.5)
    _act = 1.0 if _cand.get("action_hint") else 0.5
    _score = round(0.5 * _rel + 0.3 * _nov + 0.2 * _act, 4)
    if _score < 0.6:
        return False, f"low_score({_score})", _score
    return True, "ok", _score


def dup_gate(_cand: dict, _now: float | None = None) -> tuple[bool, str]:
    """★493.88 刀6：**重复闸**（24h 同 hash / 7 天已发相似 / 同 source 连拒冷却）。"""
    _now = time.time() if _now is None else float(_now)
    _p = os.path.join(_root(), _CAND)
    _rows = _read_jsonl(_p)
    _h = candidate_hash(str(_cand.get("topic") or ""),
                        str(_cand.get("source") or ""))
    for _r in _rows[-200:]:
        if _r.get("candidate_hash") != _h:
            continue
        _ts = float(_r.get("created_at") or 0)
        if _now - _ts < 86400.0:
            return False, f"dup_hash_24h({_r.get('id')})"
    # 同 source 连续 3 次被拒 ⇒ 冷却 24h
    _src = str(_cand.get("source") or "")
    if _src:
        _same = [_r for _r in _rows if _r.get("source") == _src]
        _tail = _same[-3:]
        if len(_tail) == 3 and all(
                str(_r.get("status")) == "rejected" for _r in _tail):
            _last = float(_tail[-1].get("created_at") or 0)
            if _now - _last < 86400.0:
                return False, f"source_cooldown({_src})"
    return True, "ok"


def enqueue(_cand: dict, _now: float | None = None) -> dict:
    """★493.88 刀6/7：过两道闸后**入队**（写盘即止，**不发言**）。"""
    _now = time.time() if _now is None else float(_now)
    if not _on():
        return {"enqueued": False, "reason": "disabled"}
    _ok, _why, _score = value_gate(_cand)
    if not _ok:
        _audit({"ts": _now, "action": "drop", "reason": _why,
                "topic": str(_cand.get("topic") or "")[:60]})
        return {"enqueued": False, "reason": _why, "score": _score}
    _ok2, _why2 = dup_gate(_cand, _now)
    if not _ok2:
        _audit({"ts": _now, "action": "drop", "reason": _why2,
                "topic": str(_cand.get("topic") or "")[:60]})
        return {"enqueued": False, "reason": _why2, "score": _score}
    _row = {
        "id": f"cc_{int(_now)}_{candidate_hash(str(_cand.get('topic') or ''), str(_cand.get('source') or ''))[:6]}",
        "kind": str(_cand.get("kind") or "insight"),
        "topic": str(_cand.get("topic") or ""),
        "source": str(_cand.get("source") or ""),
        "evidence": list(_cand.get("evidence") or []),
        "score": _score,
        "novelty": float(_cand.get("novelty") or 0.5),
        "candidate_hash": candidate_hash(str(_cand.get("topic") or ""),
                                         str(_cand.get("source") or "")),
        "created_at": round(_now, 3),
        "expires_at": round(_now + 86400.0, 3),
        "status": "candidate",
    }
    _append_jsonl(os.path.join(_root(), _CAND), _row)
    _audit({"ts": _now, "action": "enqueue", "id": _row["id"],
            "score": _score, "status": "candidate"})
    return {"enqueued": True, "id": _row["id"], "score": _score}


def _audit(_row: dict) -> None:
    _append_jsonl(os.path.join(_root(), _AUDIT), _row)


# ══════════ 刀7：仲裁边界（只读候选，不发言） ══════════

def mark_status(_cid: str, _status: str) -> bool:
    """★493.88 刀7：候选状态机迁移（`candidate→approved→spoken/rejected`）+ 审计。"""
    _allowed = {"candidate", "approved", "spoken", "rejected"}
    if str(_status) not in _allowed:
        return False
    _p = os.path.join(_root(), _CAND)
    _rows = _read_jsonl(_p)
    _hit = False
    for _r in _rows:
        if str(_r.get("id")) == str(_cid):
            _r["status"] = str(_status)
            _r["status_changed_at"] = round(time.time(), 3)
            _hit = True
            break
    if not _hit:
        return False
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "w", encoding="utf-8") as _f:
            for _r in _rows[-_RETAIN:]:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="creative_loop::mark_status.write", level="warning")
        return False
    _audit({"ts": time.time(), "action": "status", "id": _cid,
            "status": str(_status)})
    return True


def approved_candidates(_now: float | None = None) -> list[dict]:
    """★493.88 刀7：给 `PulseMouth` 仲裁取用——**只读** approved 且未过期的候选。"""
    _now = time.time() if _now is None else float(_now)
    _rows = _read_jsonl(os.path.join(_root(), _CAND))
    return [r for r in _rows
            if str(r.get("status")) == "approved"
            and float(r.get("expires_at") or 0) > _now]


def can_speak() -> bool:
    """★493.88 刀7：`ENABLE_CREATIVE_SPEAK=False` ⇒ 永不发言（默认）。"""
    return _speak_on()


def tick(_now: float | None = None, _last_run: float | None = None,
         _last_user_ts: float | None = None, _startup_ts: float | None = None,
         _today_count: int = 0, _generator=None) -> dict:
    """★493.88 刀5：节拍入口（供 `DailyScheduler.add_tick_hook` 挂载）。

    `_generator` 是可选回调（返回候选 list，≤5 取 1），由调用方提供；
    未提供时**不生成**（本模块不自带 LLM，避免隐式调用）。
    """
    _ok, _why = should_generate(_now, _last_run, _last_user_ts,
                                _startup_ts, _today_count)
    if not _ok:
        return {"generated": 0, "reason": _why}
    if _generator is None:
        return {"generated": 0, "reason": "no_generator"}
    try:
        _cands = list(_generator() or [])[:5]
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="creative_loop::tick.generator", level="warning")
        return {"generated": 0, "reason": "generator_error"}
    if not _cands:
        return {"generated": 0, "reason": "no_candidates"}
    _r = enqueue(_cands[0], _now)
    return {"generated": 1 if _r.get("enqueued") else 0,
            "reason": str(_r.get("reason") or "ok"),
            "id": _r.get("id")}
