# -*- coding: utf-8 -*-
"""★493.471 L16：噪声限频/聚合门（默认关；开关关时调用方逐字走旧日志）。"""
from __future__ import annotations

import threading
import time

from nucleus._silent_except import silent_exc


def is_noise_throttle_on() -> bool:
    try:
        import config as _c49471n
        return bool(getattr(_c49471n, "M49471_NOISE_THROTTLE", False))
    except Exception as _e49471n:
        silent_exc(_e49471n, "noise_throttle.is_on", level="debug")
        return False


class NoiseGate:
    """同一签名窗口内只放行一条日志，并累计 suppressed；提供 stats/reset。"""

    def __init__(self, window_s: float = 300.0) -> None:
        self._lock = threading.RLock()
        self._window = float(window_s)
        self._items: dict[str, dict] = {}

    def hit(self, key: str, window_s: float | None = None) -> tuple[bool, dict]:
        _k = str(key)
        _w = self._window if window_s is None else float(window_s)
        _now = time.time()
        try:
            with self._lock:
                _it = self._items.get(_k)
                if _it is None:
                    _it = {"first_ts": _now, "last_ts": _now, "total": 1,
                           "suppressed": 0, "last_emit_ts": _now, "emitted": 1}
                    self._items[_k] = _it
                    return True, dict(_it)
                _it["total"] = int(_it.get("total", 0)) + 1
                _it["last_ts"] = _now
                if _now - float(_it.get("last_emit_ts") or 0.0) >= _w:
                    _it["last_emit_ts"] = _now
                    _it["emitted"] = int(_it.get("emitted", 0)) + 1
                    return True, dict(_it)
                _it["suppressed"] = int(_it.get("suppressed", 0)) + 1
                return False, dict(_it)
        except Exception as _e:
            silent_exc(_e, "noise_throttle.NoiseGate.hit", level="debug")
            return True, {}

    def mark_transition(self, key: str) -> None:
        try:
            with self._lock:
                _it = self._items.get(str(key))
                if _it is not None:
                    _it["last_emit_ts"] = 0.0
        except Exception as _e:
            silent_exc(_e, "noise_throttle.NoiseGate.mark_transition", level="debug")

    def stats(self) -> dict:
        try:
            with self._lock:
                _total = sum(int(v.get("total", 0)) for v in self._items.values())
                _sup = sum(int(v.get("suppressed", 0)) for v in self._items.values())
                return {"keys": len(self._items), "total": _total,
                        "suppressed": _sup,
                        "items": {k: dict(v) for k, v in self._items.items()}}
        except Exception as _e:
            silent_exc(_e, "noise_throttle.NoiseGate.stats", level="debug")
            return {"keys": 0, "total": 0, "suppressed": 0, "items": {}}

    def reset(self) -> None:
        try:
            with self._lock:
                self._items.clear()
        except Exception as _e:
            silent_exc(_e, "noise_throttle.NoiseGate.reset", level="debug")
