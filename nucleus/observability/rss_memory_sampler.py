# -*- coding: utf-8 -*-
"""★493.471 L20：RSS 健康快照按需 tracemalloc 采样（默认关；零常驻开销）。

约束：
  * 总开关 `M49471_RSS_TRACEMALLOC_SAMPLE=False`（默认关）：关时调用方**不调用本模块**，
    tracemalloc 不 start、快照无新增字段；
  * 开时只在健康快照处按需短窗采样（start → 短窗 → take_snapshot → stop + 清理），
    只保存 top 分配摘要（安全字段：文件名/行号/size_kb/count）；
  * 限频（`M49471_RSS_SAMPLE_MIN_INTERVAL_S`）+ 触发条件可配置
    （`M49471_RSS_SAMPLE_RSS_THRESHOLD_MB` / `M49471_RSS_SAMPLE_DELTA_MB` / force 人工入口）；
  * 采样文件原子写到 `data/monitor/memory_samples/`（测试可用 `M49471_RSS_SAMPLE_DIR`
    或 out_dir 覆盖）；
  * 任何异常 fail-open：只记 error 字段/日志，不阻断健康快照。
"""
from __future__ import annotations

import json
import os
import threading
import time

from nucleus._silent_except import silent_exc

_LOCK = threading.Lock()
_STATE: dict = {
    "last_ts": 0.0,
    "last_sample_ts": 0.0,
    "count": 0,
    "errors": 0,
    "last_file": "",
    "last_rss_mb": None,
    "last_top": [],
}


def _cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"rss_memory_sampler._cfg:{name}", level="debug")
        return default


def is_m49471_enabled() -> bool:
    return bool(_cfg("M49471_RSS_TRACEMALLOC_SAMPLE", False))


def _sample_dir(out_dir: str | None = None) -> str:
    _d = str(out_dir or _cfg("M49471_RSS_SAMPLE_DIR", "") or "")
    if not _d:
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        _d = os.path.join(_root, "data", "monitor", "memory_samples")
    return _d


def _write_atomic(path: str, payload: dict) -> bool:
    _tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump(payload, _f, ensure_ascii=False)
            _f.flush()
            os.fsync(_f.fileno())
        os.replace(_tmp, path)
        return True
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="rss_memory_sampler.write_atomic", level="debug")
        try:
            if os.path.isfile(_tmp):
                os.remove(_tmp)
        except OSError as _e2:  # noqa: BLE001
            silent_exc(_e2, where="rss_memory_sampler.write_atomic.cleanup",
                       level="debug")
        return False


def _trigger_ok(rss_mb, rss_delta_mb) -> tuple:
    _thr = float(_cfg("M49471_RSS_SAMPLE_RSS_THRESHOLD_MB", 0.0) or 0.0)
    _delta = float(_cfg("M49471_RSS_SAMPLE_DELTA_MB", 0.0) or 0.0)
    if _thr > 0 or _delta > 0:
        if (_thr > 0 and isinstance(rss_mb, (int, float))
                and not isinstance(rss_mb, bool) and float(rss_mb) >= _thr):
            return True, "rss_threshold"
        if (_delta > 0 and isinstance(rss_delta_mb, (int, float))
                and not isinstance(rss_delta_mb, bool)
                and float(rss_delta_mb) >= _delta):
            return True, "rss_delta"
        return False, "below_trigger"
    return True, "snapshot"


def collect_memory_sample(*, rss_mb=None, rss_delta_mb=None, force: bool = False,
                          now: float | None = None,
                          out_dir: str | None = None) -> dict:
    """按需采样一次，返回 additive 快照块（永不抛）。"""
    _t0 = float(time.time() if now is None else now)
    _base = {
        "enabled": True, "sampled": False, "window_s": 0.0, "top": [],
        "sampled_ts": None, "error": None, "reason": "",
        "stopped_preexisting": False,
    }
    if not is_m49471_enabled():
        _base["enabled"] = False
        _base["reason"] = "disabled"
        return _base
    try:
        _min_iv = float(_cfg("M49471_RSS_SAMPLE_MIN_INTERVAL_S", 300.0) or 300.0)
        with _LOCK:
            _last = float(_STATE.get("last_ts") or 0.0)
            if (not force) and _last > 0 and (_t0 - _last) < _min_iv:
                _base["reason"] = "throttled"
                _base["last_sample_ts"] = _STATE.get("last_sample_ts")
                _base["last_top"] = list(_STATE.get("last_top") or [])
                _base["last_file"] = _STATE.get("last_file") or ""
                return _base
        _ok, _why = (True, "forced") if force else _trigger_ok(rss_mb, rss_delta_mb)
        if not _ok:
            _base["reason"] = _why
            return _base

        import tracemalloc as _tm
        _window = float(_cfg("M49471_RSS_SAMPLE_WINDOW_S", 0.1) or 0.0)
        _window = max(0.0, min(_window, 2.0))
        _top_n = int(_cfg("M49471_RSS_SAMPLE_TOP", 10) or 10)
        _top_n = max(1, min(_top_n, 50))
        _started_here = False
        _was_tracing = bool(_tm.is_tracing())
        _top: list = []
        try:
            if not _was_tracing:
                _tm.start(5)
                _started_here = True
            if _window > 0:
                time.sleep(_window)
            _snap = _tm.take_snapshot()
            for _st in _snap.statistics("lineno")[:_top_n]:
                _tb = getattr(_st, "traceback", None)
                _fr = _tb[0] if _tb else None
                _file = os.path.basename(
                    str(getattr(_fr, "filename", "") or ""))[:200]
                _lineno = int(getattr(_fr, "lineno", 0) or 0)
                _top.append({
                    "file": _file,
                    "lineno": _lineno,
                    "size_kb": round(float(_st.size) / 1024.0, 2),
                    "count": int(_st.count),
                })
        finally:
            # ★493.471 补正 P1-7：预开启（如 377 resident）也必须停止并清理，不得常驻
            if _tm.is_tracing():
                _tm.stop()
        _tracing_after = bool(_tm.is_tracing())
        _rss = (round(float(rss_mb), 1)
                if isinstance(rss_mb, (int, float))
                and not isinstance(rss_mb, bool) else None)
        _payload = {
            "ts": round(_t0, 3),
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(_t0)),
            "rss_mb": _rss,
            "rss_delta_mb": (rss_delta_mb
                             if isinstance(rss_delta_mb, (int, float))
                             and not isinstance(rss_delta_mb, bool) else None),
            "window_s": round(_window, 3),
            "top_n": _top_n,
            "top": _top,
            "tracemalloc_tracing_after": _tracing_after,
            "stopped_preexisting": bool(_was_tracing),
        }
        _dir = _sample_dir(out_dir)
        _fname = "memory_sample_%s_%03d.json" % (
            time.strftime("%Y%m%d_%H%M%S", time.localtime(_t0)),
            int(_t0 * 1000) % 1000)
        _path = os.path.join(_dir, _fname)
        _written = _write_atomic(_path, _payload)
        _out = {
            **_base,
            "sampled": True,
            "window_s": round(_window, 3),
            "top": _top,
            "sampled_ts": round(_t0, 3),
            "reason": _why,
            "path": (_path if _written else ""),
            "written": bool(_written),
            "tracemalloc_tracing_after": _tracing_after,
            "stopped_preexisting": bool(_was_tracing),
            "error": (None if _written else "write_failed"),
        }
        with _LOCK:
            _STATE["last_ts"] = _t0
            _STATE["count"] = int(_STATE.get("count", 0)) + 1
            _STATE["last_sample_ts"] = _t0
            _STATE["last_top"] = _top
            _STATE["last_file"] = _path if _written else ""
            _STATE["last_rss_mb"] = _rss
            if not _written:
                _STATE["errors"] = int(_STATE.get("errors", 0)) + 1
        return _out
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="rss_memory_sampler.collect_memory_sample", level="warning")
        with _LOCK:
            _STATE["errors"] = int(_STATE.get("errors", 0)) + 1
        _base["error"] = type(_e).__name__
        _base["reason"] = "error"
        return _base


def m49471_memory_sample_stats() -> dict:
    with _LOCK:
        return {
            "last_ts": _STATE.get("last_ts"),
            "last_sample_ts": _STATE.get("last_sample_ts"),
            "count": _STATE.get("count"),
            "errors": _STATE.get("errors"),
            "last_file": _STATE.get("last_file"),
            "last_rss_mb": _STATE.get("last_rss_mb"),
        }


def reset_m49471_memory_sample_state() -> None:
    with _LOCK:
        _STATE["last_ts"] = 0.0
        _STATE["last_sample_ts"] = 0.0
        _STATE["count"] = 0
        _STATE["errors"] = 0
        _STATE["last_file"] = ""
        _STATE["last_rss_mb"] = None
        _STATE["last_top"] = []
