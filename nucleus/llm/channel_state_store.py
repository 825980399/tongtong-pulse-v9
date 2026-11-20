# -*- coding: utf-8 -*-
"""★491-3 / 491-4：LLM 渠道状态持久化 + 每月 15 号最小探测复活。

纯治理层，不参与渠道调用本身：
  - 491-3：按 HTTP 错误分状态落盘 data/monitor/llm_channel_state.json，
    选路时跳过 exhausted/dead/未到期 rate_limited；
  - 491-4：每月 15 号（本地时间）对 exhausted 的月度免费渠道发
    max_tokens=1 的最小探测，成功复活、连续 3 月失败标 dead。

纪律：每刀独立开关，关掉首行即返回，不读写文件、不发探针、不改选路。
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("M491ChannelState")

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STATE_PATH = os.path.join(_ROOT, "data", "monitor", "llm_channel_state.json")

_LOCK = threading.RLock()
_STATES: dict[str, dict] = {}
_LAST_RESET_MONTH = ""
_LOADED = False

#: 允许的状态（与任务书一致）
_OK = "ok"
_EXHAUSTED = "exhausted"
_RATE_LIMITED = "rate_limited"
_AUTH_FAILED = "auth_failed"
_DEAD = "dead"


def _cfg(name: str, default: Any) -> Any:
    try:
        import config
        return getattr(config, name, default)
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::_cfg", level="debug")
        return default


def persist_on() -> bool:
    return bool(_cfg("ENABLE_M491_CHANNEL_STATE_PERSIST", False))


def revive_on() -> bool:
    return bool(_cfg("ENABLE_M491_MONTHLY_REVIVE", False))


def _path() -> str:
    return str(_cfg("M491_CHANNEL_STATE_PATH", "") or _STATE_PATH)


def reset_for_tests() -> None:
    """清空进程内状态（测试隔离；不删磁盘文件）。"""
    global _LAST_RESET_MONTH, _LOADED
    with _LOCK:
        _STATES.clear()
        _LAST_RESET_MONTH = ""
        _LOADED = False


_M49381_SMOKE_CACHE: dict | None = None


def _m49381_smoke_ok_map() -> dict:
    """★493.81 刀3：读 `channel_smoke_49380.json`，返回 `{渠道名: {http,elapsed_ms}}`（仅 ok 的）。

    这是「smoke 实证」，用来把被 `next_revive_at` 锁死的 `exhausted` 死状态**在加载时**
    归一成 `ok`。只读不写；文件缺失/损坏 ⇒ 空 map（不猜、不改任何状态）。
    """
    global _M49381_SMOKE_CACHE
    if _M49381_SMOKE_CACHE is not None:
        return _M49381_SMOKE_CACHE
    _out: dict = {}
    try:
        import json as _json
        _p = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))),
            "data", "monitor", "channel_smoke_49380.json")
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8", errors="replace") as _f:
                _d = _json.load(_f)
            for _r in (_d.get("rows") or []):
                if (isinstance(_r, dict) and _r.get("name")
                        and _r.get("ok") and int(_r.get("http") or 0) == 200):
                    _out[str(_r["name"])] = {
                        "http": int(_r.get("http") or 0),
                        "elapsed_ms": _r.get("elapsed_ms")}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m491_channel_state::_m49381_smoke_ok_map",
                   level="debug")
    _M49381_SMOKE_CACHE = _out
    return _out


def _load_locked() -> None:
    global _LAST_RESET_MONTH, _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        if os.path.exists(_path()):
            with open(_path(), "r", encoding="utf-8", errors="replace") as _f:
                _d = json.load(_f)
            if isinstance(_d, dict):
                _rows = _d.get("channels") or {}
                if isinstance(_rows, dict):
                    for _k, _v in _rows.items():
                        if isinstance(_v, dict):
                            _row = dict(_v)
                            # ★493.80 刀2（星轨实测：493.79 只改了文件，活体加载后又写回）：
                            #   `auth_failed + fail_count=0` = **初始化占位**，不是真鉴权失败
                            #   （scnet 就是这个状态，key 在启动终端没设也会这样）。
                            #   加载时归一成 `unknown`，并留 `auth_fail_unverified` 标记；
                            #   之后真实 401/402 会走 note_http_status 记成 auth_failed + fail_count≥1。
                            if (str(_row.get("state")) == _AUTH_FAILED
                                    and int(_row.get("fail_count") or 0) == 0):
                                _row["state"] = "unknown"
                                _row["last_error"] = (
                                    "auth_fail_unverified(493.80: fail_count=0 属初始化占位)")
                            # ★493.81 刀3（493.80 刀6 返工）：**smoke 实证优先于死状态**。
                            #   旧状态 `exhausted` + `next_revive_at` 锁到下月 15 号，但
                            #   `channel_smoke_49380.json` 已实测 200 OK（额度真恢复）。
                            #   只在**加载路径**归一（磁盘改了会被活体写回覆盖，这是
                            #   493.79/493.80 连续两次「声称已刷新但文件没变」的病根）。
                            _sm = _m49381_smoke_ok_map().get(str(_k))
                            if _sm and str(_row.get("state")) in (
                                    _EXHAUSTED, _DEAD, "exhausted", "dead"):
                                _row["state"] = "ok"
                                _row["fail_count"] = 0
                                _row["next_revive_at"] = 0.0
                                _row["last_error"] = (
                                    f"smoke_ok_49380(http={_sm.get('http')}, "
                                    f"{_sm.get('elapsed_ms')}ms) → 493.81 归一恢复")
                            _STATES[str(_k)] = _row
                _LAST_RESET_MONTH = str(_d.get("last_reset_month") or "")
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::_load_locked", level="debug")


def _save_locked() -> bool:
    """原子写（tmp + os.replace），写前经 guard_write 守卫。"""
    _p = _path()
    try:
        from nucleus.data.write_guard import guard_write
        if not guard_write(_p, explicit=False, component="M491ChannelState"):
            return False
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::_save_locked:guard", level="debug")
        return False
    _snap = {"channels": {k: dict(v) for k, v in _STATES.items()},
             "last_reset_month": _LAST_RESET_MONTH,
             "updated_at": round(time.time(), 3)}
    try:
        os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
        _tmp = _p + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump(_snap, _f, ensure_ascii=False, indent=2)
            _f.flush()
        os.replace(_tmp, _p)
        return True
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::_save_locked:write", level="debug")
        return False


def _row_locked(name: str) -> dict:
    _r = _STATES.get(name)
    if _r is None:
        _r = {"state": _OK, "fail_count": 0, "next_revive_at": 0.0,
              "probe_fail_months": 0, "last_error": ""}
        _STATES[name] = _r
    return _r


def _next_month_reset_ts(now_ts: float) -> float:
    """★492.5-5：exhausted 的下次复活时间戳（纯诊断，不参与月度复活门控）。

    取 config.M491_MONTHLY_RESET_DAY（默认15）所在"下一次月内该日"零点 + 随机0-59分，
    与 491-4 月度复活口径一致，便于在账本里直观看到复活档期。
    """
    import datetime as _dt
    import random as _rnd
    _day = int(_cfg("M491_MONTHLY_RESET_DAY", 15))
    _t = _dt.datetime.fromtimestamp(float(now_ts))
    if _t.day >= _day:
        _nm = _t.month + 1
        if _nm > 12:
            _y, _m = _t.year + 1, 1
        else:
            _y, _m = _t.year, _nm
    else:
        _y, _m = _t.year, _t.month
    _target = _dt.datetime(_y, _m, _day, 0, 0, 0)
    _target += _dt.timedelta(minutes=_rnd.randint(0, 59))
    return _target.timestamp()


def mark_http_error(name: str, status_code: int,
                    error_type: str = "") -> dict | None:
    """491-3：按 HTTP 状态码记账。关开关时首行返回（逐字回改前）。

    - 403/quota_exhausted 连续 M491_HTTP_EXHAUST_THRESHOLD 次 → exhausted；
    - 429 → rate_limited，M491_RATE_LIMIT_REVIVE_SEC 后自动恢复；
    - 401/402 → auth_failed（鉴权/欠费，修法与额度耗尽不同，不自动恢复）。
    """
    if not persist_on():
        return None
    try:
        with _LOCK:
            _load_locked()
            _r = _row_locked(str(name))
            _now = time.time()
            _r["last_error"] = str(error_type or status_code)
            if status_code == 429:
                _r["state"] = _RATE_LIMITED
                _r["next_revive_at"] = _now + float(
                    _cfg("M491_RATE_LIMIT_REVIVE_SEC", 60.0))
            elif status_code in (401, 402):
                _r["state"] = _AUTH_FAILED
                _r["next_revive_at"] = 0.0
                # ★493.79 刀7（账本 #35）：auth_failed 也累加 fail_count，否则
                #   「fail_count=0 的 auth_failed」无法区分「初始化占位」与「真失败」，
                #   排查时看不出是否真的请求过（scnet 就是这个状态）。
                _r["fail_count"] = int(_r.get("fail_count", 0)) + 1
            elif status_code == 403:
                _r["fail_count"] = int(_r.get("fail_count", 0)) + 1
                if _r["fail_count"] >= int(_cfg("M491_HTTP_EXHAUST_THRESHOLD", 3)):
                    _r["state"] = _EXHAUSTED
                    # ★492.5-5：诊断用写"下月15号+随机分"（默认开）；关 ⇒ 回退 0.0 哨兵
                    _r["next_revive_at"] = (
                        _next_month_reset_ts(_now)
                        if bool(_cfg("ENABLE_M4925_CHANNEL_NEXT_REVIVE", True))
                        else 0.0)
            _save_locked()
            return dict(_r)
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::mark_http_error", level="debug")
        return None


def mark_success(name: str) -> None:
    """调用成功 → 恢复 ok 并清零计数（不置顶、不动 priority）。"""
    if not persist_on():
        return
    try:
        with _LOCK:
            _load_locked()
            _r = _row_locked(str(name))
            _r.update({"state": _OK, "fail_count": 0, "next_revive_at": 0.0,
                       "probe_fail_months": 0, "last_error": ""})
            _save_locked()
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::mark_success", level="debug")


def state_of(name: str) -> str:
    """读状态；rate_limited 到期自动视为 ok（内存 + 落盘）。"""
    if not persist_on():
        return _OK
    try:
        with _LOCK:
            _load_locked()
            _r = _STATES.get(str(name))
            if not _r:
                return _OK
            _st = str(_r.get("state") or _OK)
            if _st == _RATE_LIMITED and time.time() >= float(
                    _r.get("next_revive_at", 0.0)):
                _r.update({"state": _OK, "fail_count": 0, "next_revive_at": 0.0})
                _save_locked()
                return _OK
            return _st
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::state_of", level="debug")
        return _OK


def filter_candidates(candidates: list) -> list:
    """491-3 选路接线：跳过 exhausted/dead/auth_failed/未到期 rate_limited。

    关开关时**原样返回**（逐字回改前），且不读状态文件。
    """
    if not persist_on():
        return candidates
    try:
        _out = []
        for _c in candidates or []:
            _name = str(_c.get("name", "")) if isinstance(_c, dict) else ""
            if _name and state_of(_name) in (
                    _EXHAUSTED, _DEAD, _AUTH_FAILED, _RATE_LIMITED):
                continue
            _out.append(_c)
        return _out
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::filter_candidates", level="debug")
        return candidates


def snapshot() -> dict:
    """只读快照（诊断 / 单测）。"""
    if not persist_on():
        return {}
    with _LOCK:
        _load_locked()
        return {"channels": {k: dict(v) for k, v in _STATES.items()},
                "last_reset_month": _LAST_RESET_MONTH}


# ---------------------------------------------------------------------------
# 491-4：每月 15 号最小探测复活
# ---------------------------------------------------------------------------
def _monthly_channels() -> list[dict]:
    """取 quota_type == monthly_free 的渠道配置（只读，不改 enabled/priority）。"""
    try:
        import config
        _pool = (getattr(config, "REMOTE_API_CHANNELS", None) or {}).get(
            "default_channels") or []
        return [dict(_c) for _c in _pool
                if isinstance(_c, dict)
                and str(_c.get("quota_type", "")) == "monthly_free"]
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::_monthly_channels", level="debug")
        return []


def _probe(channel: dict) -> bool:
    """最小探测：复用 channel_client.call_channel，max_tokens=1。

    不复用 PulseLung._call_channel（其字段策略会覆盖 max_tokens，且拿不到状态码）。
    """
    try:
        from nucleus.reasoning.channel_client import call_channel
        _r = call_channel(channel, "ping", max_tokens=1, timeout=10,
                          is_probe=True)
        return bool(isinstance(_r, dict) and _r.get("ok"))
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::_probe", level="debug")
        return False


def tick_monthly_revive(now=None, probe=None, channels=None) -> dict | None:
    """491-4：本地日期 ≥ M491_MONTHLY_RESET_DAY 时，对 exhausted 的月度免费渠道探测。

    幂等：last_reset_month 落盘，同月重复启动不重复跑。
    成功 → ok（回到配置原 priority，绝不置顶）；失败 → 保持 exhausted，
    连续 M491_MONTHLY_DEAD_AFTER 个月失败 → dead + WARNING。
    `now` 用 naive datetime 注入（测试用），`probe` 可注入假探测函数。
    """
    if not revive_on():
        return None
    try:
        import datetime as _dt
        global _LAST_RESET_MONTH
        _now = now if now is not None else _dt.datetime.now()
        _day = int(_cfg("M491_MONTHLY_RESET_DAY", 15))
        _month = _now.strftime("%Y-%m")
        if _now.day < _day:
            return None
        with _LOCK:
            _load_locked()
            if _LAST_RESET_MONTH == _month:
                return {"ran": False, "reason": "already_this_month",
                        "month": _month}
            _targets = [(_n, _r) for _n, _r in list(_STATES.items())
                        if str(_r.get("state")) == _EXHAUSTED]
            _LAST_RESET_MONTH = _month
            _pool = channels if channels is not None else _monthly_channels()
            _by_name = {str(_c.get("name")): _c for _c in _pool}
            _res = {"ran": True, "month": _month, "checked": len(_targets),
                    "revived": [], "still": [], "dead": []}
            for _name, _row in _targets:
                _ch = _by_name.get(_name)
                if not _ch:
                    _res["still"].append(_name)
                    continue
                _ok = bool((probe or _probe)(_ch))
                if _ok:
                    _row.update({"state": _OK, "fail_count": 0,
                                 "next_revive_at": 0.0,
                                 "probe_fail_months": 0, "last_error": ""})
                    _res["revived"].append(_name)
                else:
                    _months = int(_row.get("probe_fail_months", 0)) + 1
                    _row["probe_fail_months"] = _months
                    if _months >= int(_cfg("M491_MONTHLY_DEAD_AFTER", 3)):
                        _row["state"] = _DEAD
                        _res["dead"].append(_name)
                        _module_logger.warning(
                            "[491-4] 渠道 %s 连续 %d 月探测失败，标 dead（模型可能已下线）",
                            _name, _months)
                    else:
                        _res["still"].append(_name)
            _save_locked()
            return _res
    except Exception as _e:
        silent_exc(_e, where="m491_channel_state::tick_monthly_revive", level="debug")
        return None
