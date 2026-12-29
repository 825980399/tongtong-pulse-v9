# -*- coding: utf-8 -*-
"""★493.471 L18：LLM 429 限流退避 / 冷却熔断（默认关；关时调用方走旧行为）。"""
from __future__ import annotations

import datetime
import random
import threading
import time

from nucleus._silent_except import silent_exc

_LOCK = threading.RLock()
_STATE: dict[str, dict] = {}
_TOTALS = {"rate_limit": 0, "retries": 0, "tripped": 0,
           "skipped_open": 0, "success_reset": 0, "half_open_probes": 0}


def _cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:
        silent_exc(_e, f"rate_limit_backoff._cfg({name})", level="debug")
        return default


def is_enabled(cfg=None) -> bool:
    try:
        if cfg is not None:
            return bool(getattr(cfg, "M49471_LLM_429_BACKOFF", False))
        return bool(_cfg("M49471_LLM_429_BACKOFF", False))
    except Exception as _e:
        silent_exc(_e, "rate_limit_backoff.is_enabled", level="debug")
        return False


def parse_retry_after(value) -> float | None:
    """解析 Retry-After（秒数或 HTTP-date）；非法返回 None。"""
    if value is None:
        return None
    try:
        _s = str(value).strip()
        if not _s:
            return None
        try:
            _f = float(_s)
            return max(0.0, min(300.0, _f))
        except (TypeError, ValueError) as _e_f:
            silent_exc(_e_f, "rate_limit_backoff.parse_retry_after.float", level="debug")
        from email.utils import parsedate_to_datetime
        _dt = parsedate_to_datetime(_s)
        if _dt is None:
            return None
        if _dt.tzinfo is None:
            _dt = _dt.replace(tzinfo=datetime.timezone.utc)
        _now = datetime.datetime.now(datetime.timezone.utc)
        return max(0.0, min(300.0, (_dt - _now).total_seconds()))
    except Exception as _e:
        silent_exc(_e, "rate_limit_backoff.parse_retry_after", level="debug")
        return None


def _key_state(key: str) -> dict:
    _k = str(key or "default")
    _st = _STATE.get(_k)
    if not isinstance(_st, dict):
        _st = {"failures": 0, "open_until": 0.0, "half_open": False,
               "rate_limit_count": 0, "tripped": 0, "last_wait": 0.0,
               "last_ts": 0.0}
        _STATE[_k] = _st
    return _st


def before_call(key: str, now: float | None = None) -> tuple[bool, float, dict]:
    """调用前熔断检查：冷却内拒；冷却后半开探测一次放行。"""
    if not is_enabled():
        return True, 0.0, {}
    _now = float(now if now is not None else time.time())
    with _LOCK:
        _st = _key_state(key)
        _open = float(_st.get("open_until") or 0.0)
        if _open > _now:
            _TOTALS["skipped_open"] += 1
            return False, _open - _now, dict(_st)
        if _open > 0.0 and _open <= _now and not _st.get("half_open"):
            _st["half_open"] = True
            _TOTALS["half_open_probes"] += 1
        return True, 0.0, dict(_st)


def on_rate_limit(key: str, retry_after=None, attempt: int = 0,
                  cfg=None, will_retry: bool = False) -> tuple[float, dict]:
    """记录一次 429，返回建议退避秒数与状态。

    ★493.471 补正 P1-1：仅当调用方真实会重试（`will_retry=True`）才累加
    `_TOTALS["retries"]`；429 原始次数始终记 `rate_limit`。
    """
    if not is_enabled(cfg):
        return 0.0, {}
    _now = time.time()
    try:
        _raw_thr = (_cfg("M49471_LLM_429_THRESHOLD", 3) if cfg is None
                    else getattr(cfg, "M49471_LLM_429_THRESHOLD", 3))
        _threshold = int(_raw_thr or 3)
    except (TypeError, ValueError) as _e_th:
        silent_exc(_e_th, "rate_limit_backoff.threshold", level="debug")
        _threshold = 3
    try:
        _raw_cd = (_cfg("M49471_LLM_429_COOLDOWN_S", 30.0) if cfg is None
                   else getattr(cfg, "M49471_LLM_429_COOLDOWN_S", 30.0))
        _cooldown = float(_raw_cd or 30.0)
    except (TypeError, ValueError) as _e_cd:
        silent_exc(_e_cd, "rate_limit_backoff.cooldown", level="debug")
        _cooldown = 30.0
    _ra = parse_retry_after(retry_after)
    with _LOCK:
        _st = _key_state(key)
        _st["failures"] = int(_st.get("failures", 0)) + 1
        _st["rate_limit_count"] = int(_st.get("rate_limit_count", 0)) + 1
        _st["last_ts"] = _now
        _TOTALS["rate_limit"] += 1
        if _st.get("half_open"):
            _st["open_until"] = _now + max(0.0, _cooldown)
            _st["half_open"] = False
            _st["tripped"] = int(_st.get("tripped", 0)) + 1
            _TOTALS["tripped"] += 1
        elif int(_st["failures"]) >= max(1, _threshold):
            _st["open_until"] = _now + max(0.0, _cooldown)
            _st["tripped"] = int(_st.get("tripped", 0)) + 1
            _TOTALS["tripped"] += 1
        if _ra is not None and _ra > 0:
            _wait = min(_ra, max(1.0, _cooldown)) if _cooldown > 0 else _ra
        else:
            _base = 0.5 * (2 ** min(max(0, int(attempt)), 4))
            _wait = min(_base + random.uniform(0.0, 0.25), max(1.0, _cooldown))
        _wait = max(0.0, float(_wait))
        _st["last_wait"] = _wait
        if will_retry:
            _TOTALS["retries"] += 1
        return _wait, dict(_st)


def note_retry(key: str = "") -> None:
    """★493.471 补正 P1-1：真实发生一次重试才累加 retries（与 429 原始次数分开）。"""
    if not is_enabled():
        return
    with _LOCK:
        _TOTALS["retries"] += 1


def on_success(key: str, cfg=None) -> None:
    if not is_enabled(cfg):
        return
    with _LOCK:
        _st = _key_state(key)
        if _st.get("failures") or _st.get("open_until") or _st.get("half_open"):
            _st["failures"] = 0
            _st["open_until"] = 0.0
            _st["half_open"] = False
            _TOTALS["success_reset"] += 1


def stats() -> dict:
    with _LOCK:
        return {"enabled": bool(_cfg("M49471_LLM_429_BACKOFF", False)),
                "totals": dict(_TOTALS),
                "states": {k: dict(v) for k, v in _STATE.items()}}


def reset() -> None:
    with _LOCK:
        _STATE.clear()
        for _k in list(_TOTALS.keys()):
            _TOTALS[_k] = 0
