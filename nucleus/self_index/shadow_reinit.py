# -*- coding: utf-8 -*-
"""493.31 刀1：影子流启动恢复 + 生产/合成行打标 + 日增统计。

停摆定位（实测 ``data/monitor/self_query_shadow.jsonl`` 218 行、末行 ts=17:30:19、
跨两次重启 0 新增）：
  * writer ``fastpath.record_self_query_shadow`` 本身**没有** once/random/队列/采样闸，
    它是纯事件驱动：仅由 ``PulseCortex._on_chat_message``（真实入站 chat）与
    ``offline_local``（断网降级窗口）两条上游触发；
  * 17:30 后离线降级时间窗闭合（``nucleus/offline_state.py``），且无入站 chat 事件
    ⇒ 上游零触发。重启只跑 ``SelfIndexStore.load_or_build``，事件流不会自复活；
  * 更糟：``proc_gen`` 字段写的是 ``round(time.time(),3)`` 浮点时间戳，**不是**
    进程代次，无法对到活体；而 ``m49324_grow_shadow.py`` 合成行 / 历史 ``replay_*``
    演练行与生产行长得一模一样，日增口径不可信。

本模块提供三件事（不改 InfoField 派发/节流核心）：
  1. ``reinit_on_startup()``：由 ``main.start`` 非阻断调用，重启后立刻经**同一
     writer** 写一行 ``origin="startup_reinit"`` 的自查询探针，证明写链复活；
  2. ``classify_origin()``：把 live / synthetic / replay / startup 行分开，合成与
     replay 行**不计入生产影子**；
  3. ``daily_growth()``：按日统计「生产影子」新增，可带 ``proc_gen`` 对表活体。
"""
from __future__ import annotations

import json
import os
import time

from nucleus._silent_except import silent_exc

_SHADOW_REL = os.path.join("data", "monitor", "self_query_shadow.jsonl")

#: 明确不计入「生产影子」的打标（493.31 刀1 要求 4）
_NON_PRODUCTION_ORIGINS = frozenset({
    "synthetic", "replay", "startup_reinit", "test", "self_probe",
})
#: 真实对话来源：只有这两条的实事件才算生产影子
_LIVE_SOURCES = frozenset({"cortex", "offline_local"})


def classify_origin(row: dict) -> str:
    """行归属。新行读 ``origin``；历史无 ``origin`` 的行按 session_id 前缀诚实归类。

    - ★493.33 刀3：``is_synthetic is True`` 是**最高优先级**的硬标记，即便
      ``origin`` 被误写成 live 也归 synthetic（防合成流量虚增生产分母）；
    - ``origin`` 显式 → 直接返回（live / synthetic / replay / startup_reinit / ...）；
    - 历史 ``sess_m49324_*`` / ``replay_*`` → synthetic / replay（演练桩，不计生产）；
    - 历史 ``source_path`` 为 cortex / offline_local → ``live_legacy``（老生产行）；
    - 其余 → ``unknown_legacy``（口径不明，同样不计生产，避免虚增日增）。
    """
    _o = row.get("origin")
    if row.get("is_synthetic") is True:
        # 硬标记优先：即便 origin 被误写成 live 也判 synthetic（防虚增生产分母）。
        # 但若 origin 已经明确是更具体的非生产类（replay / startup_reinit /
        # synthetic / test），保留具体标签，便于日增分项统计。
        if str(_o or "") in _NON_PRODUCTION_ORIGINS:
            return str(_o)
        return "synthetic"
    if _o:
        return str(_o)
    _sid = str(row.get("session_id") or "")
    if _sid.startswith("sess_m49324_") or _sid.startswith("sess_"):
        return "synthetic"
    if _sid.startswith("replay_"):
        return "replay"
    if str(row.get("source_path") or "") in _LIVE_SOURCES:
        return "live_legacy"
    return "unknown_legacy"


def is_production_shadow(row: dict) -> bool:
    """是否「真实对话产生的生产影子」。合成/replay/启动探针一律排除。"""
    _o = classify_origin(row)
    if _o in _NON_PRODUCTION_ORIGINS or _o.startswith("unknown"):
        return False
    if _o in ("live", "live_legacy"):
        return True
    return False


def read_rows(path: str | None = None) -> list[dict]:
    _p = path or _SHADOW_REL
    _out: list[dict] = []
    if not os.path.isfile(_p):
        return _out
    try:
        with open(_p, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _out.append(json.loads(_line))
                except Exception as _e:
                    silent_exc(_e, where="shadow_reinit.read_rows.line", level="debug")
    except Exception as _e:
        silent_exc(_e, where="shadow_reinit.read_rows", level="debug")
    return _out


def daily_growth(path: str | None = None, since_ts: float = 0.0) -> dict:
    """按自然日统计影子行；返回 {date: {production, synthetic, replay,
    startup_reinit, total, latest_ts, proc_gens}}。

    ``since_ts`` 用于「重启后新增」口径：只计 ``ts > since_ts`` 的行。
    """
    _by_day: dict[str, dict] = {}
    for _r in read_rows(path):
        _ts = float(_r.get("ts") or 0)
        if _ts <= 0 or _ts <= since_ts:
            continue
        _day = time.strftime("%Y%m%d", time.localtime(_ts))
        _b = _by_day.setdefault(_day, {
            "production": 0, "synthetic": 0, "replay": 0,
            "startup_reinit": 0, "other": 0, "total": 0,
            "latest_ts": 0.0, "proc_gens": set(),
        })
        _o = classify_origin(_r)
        if is_production_shadow(_r):
            _b["production"] += 1
        elif _o in ("synthetic", "replay", "startup_reinit"):
            _b[_o] += 1
        else:
            _b["other"] += 1
        _b["total"] += 1
        _b["latest_ts"] = max(_b["latest_ts"], _ts)
        _pg = _r.get("proc_gen_live") or _r.get("proc_gen")
        if _pg:
            _b["proc_gens"].add(str(_pg))
    for _b in _by_day.values():
        _b["proc_gens"] = sorted(_b["proc_gens"])
    return _by_day


def reinit_on_startup(path: str | None = None) -> dict:
    """启动期影子流恢复探针（由 ``main.start`` 非阻断调用）。

    走**与真实对话完全相同的 writer**，不是另写一份日志：证明重启后写链可用。
    行打 ``origin="startup_reinit"`` / ``source_path="startup_reinit"``，
    明确不计入生产影子（不虚增日增）。

    ``path`` 供测试注入 tmp；生产不传 → 真实 ``data/monitor/self_query_shadow.jsonl``。
    """
    from nucleus.self_index import fastpath as _fp
    _q = "你现在有哪些器官在参与自我查询？"
    try:
        _ex = _fp.self_query_fastpath_explain(_q)
    except Exception as _e:
        silent_exc(_e, where="shadow_reinit.explain", level="debug")
        _ex = {"answer": None, "skipped_by_guard": False}
    _prev_override = _fp._SHADOW_PATH_OVERRIDE
    if path is not None:
        _fp._SHADOW_PATH_OVERRIDE = path
    try:
        _out_path = _fp.shadow_path()
        _before = read_rows(_out_path)
        _fp.record_self_query_shadow(
            _q, _ex,
            session_id="startup_reinit",
            source_path="startup_reinit",
            origin="startup_reinit",
            guard_reason=None,
            error_reason=None,
            is_synthetic=True,   # 493.33 刀3：启动探针非真实对话
        )
        _after = read_rows(_out_path)
    finally:
        _fp._SHADOW_PATH_OVERRIDE = _prev_override
    _row = _after[-1] if _after else {}
    return {
        "rows_before": len(_before),
        "rows_after": len(_after),
        "wrote": len(_after) > len(_before),
        "latest_ts": _row.get("ts"),
        "proc_gen": _row.get("proc_gen"),
        "proc_gen_live": _row.get("proc_gen_live"),
        "origin": _row.get("origin"),
        "path": _out_path,
    }
