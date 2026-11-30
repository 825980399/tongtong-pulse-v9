# -*- coding: utf-8 -*-
"""493.126 内稳态评估器（纯函数）。

约束：无 IO、无线程、无全局状态；同一输入必得同一输出。
首版（ENABLE_M493126_HOMEOSTASIS=False）只算 deviations，不产生任何 action。

六项指标（与 config.M493126_* 一一对应）：
  · memory   : rss_mb  vs [RSS_LOW_MB, RSS_HIGH_MB]
  · cpu      : cpu_pct vs CPU_HIGH_PCT（上界）
  · queue    : L0–L3 各层 depth/cap vs QUEUE_RATIO
  · lock     : 器官锁等待 p95/max vs LOCK_P95_MS / LOCK_MAX_MS
  · handler  : p95_ms vs P95_MS
  · channel  : ok/total vs CHANNEL_SUCCESS_MIN（下界）

level 分档（0 = 未超）：
  1 = 超出 <10%
  2 = 超出 10%–30%
  3 = 超出 >30%
"""
from __future__ import annotations

from typing import Any

from nucleus._silent_except import silent_exc


def _num(v: Any) -> float | None:
    """把任意输入收敛成 float 或 None（不抛）。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError) as _e_num:
        silent_exc(_e_num, where="homeostasis::_num", level="debug")
        return None


def _level_over(value: float, threshold: float) -> int:
    """上界越界程度分档：<10% ⇒ 1，10–30% ⇒ 2，>30% ⇒ 3。"""
    if threshold <= 0:
        return 0
    _ratio = (value - threshold) / threshold
    if _ratio <= 0:
        return 0
    if _ratio < 0.10:
        return 1
    if _ratio <= 0.30:
        return 2
    return 3


def _level_under(value: float, threshold: float) -> int:
    """下界越界程度分档（成功率这类"越低越差"）。"""
    if threshold <= 0:
        return 0
    _ratio = (threshold - value) / threshold
    if _ratio <= 0:
        return 0
    if _ratio < 0.10:
        return 1
    if _ratio <= 0.30:
        return 2
    return 3


def _dev(kind: str, target: str, value: float, threshold: float,
         level: int) -> dict:
    return {"kind": kind, "target": target, "value": round(float(value), 3),
            "threshold": round(float(threshold), 3), "level": int(level)}


def _cfg_get(cfg, name: str, default):
    """读配置（cfg 可能是模块，也可能是 dict）；取不到用 default。"""
    try:
        if isinstance(cfg, dict):
            return cfg.get(name, default)
        return getattr(cfg, name, default)
    except Exception as _e_cfg:
        silent_exc(_e_cfg, where="homeostasis::_cfg_get", level="debug")
        return default


def evaluate(sample: dict, cfg) -> dict:
    """输入采样，输出内稳态评估结果（永不抛异常）。

    sample 结构（缺项按 None 处理）：
      {"ts": float, "rss_mb": float|None, "cpu_pct": float|None,
       "queue": {"L0": int, ..., "caps": {...}},
       "lock": {"organ": {"count": int, "sum_ms": float, "max_ms": float}, ...},
       "p95_ms": float|None, "channel": {"total": int, "ok": int}}
    """
    _enabled = bool(_cfg_get(cfg, "ENABLE_M493126_HOMEOSTASIS", False))
    _sample = sample if isinstance(sample, dict) else {}
    _devs: list[dict] = []
    _levels = {"memory": 0, "cpu": 0, "queue": 0, "lock": 0,
               "handler": 0, "channel": 0}

    # ---------- memory ----------
    _rss = _num(_sample.get("rss_mb"))
    _rss_hi = _num(_cfg_get(cfg, "M493126_RSS_HIGH_MB", 7500.0)) or 7500.0
    _rss_lo = _num(_cfg_get(cfg, "M493126_RSS_LOW_MB", 5000.0)) or 5000.0
    if _rss is not None:
        _lv = _level_over(_rss, _rss_hi)
        if _lv:
            _devs.append(_dev("memory", "rss_high", _rss, _rss_hi, _lv))
        _lv_lo = _level_under(_rss, _rss_lo)
        if _lv_lo:
            _devs.append(_dev("memory", "rss_low", _rss, _rss_lo, _lv_lo))
        _levels["memory"] = max(_lv, _lv_lo)

    # ---------- cpu ----------
    _cpu = _num(_sample.get("cpu_pct"))
    _cpu_hi = _num(_cfg_get(cfg, "M493126_CPU_HIGH_PCT", 80.0)) or 80.0
    if _cpu is not None:
        _lv = _level_over(_cpu, _cpu_hi)
        if _lv:
            _devs.append(_dev("cpu", "cpu_high", _cpu, _cpu_hi, _lv))
        _levels["cpu"] = _lv

    # ---------- queue ----------
    _q = _sample.get("queue") or {}
    _ratio_thr = _num(_cfg_get(cfg, "M493126_QUEUE_RATIO", 0.70)) or 0.70
    if isinstance(_q, dict):
        _caps = _q.get("caps") or {}
        for _layer in ("L0", "L1", "L2", "L3"):
            _depth = _num(_q.get(_layer))
            _cap = _num((_caps or {}).get(_layer))
            if _depth is None or not _cap or _cap <= 0:
                continue
            _ratio = _depth / _cap
            _lv = _level_over(_ratio, _ratio_thr)
            if _lv:
                _devs.append(_dev("queue", f"{_layer}_watermark",
                                  _ratio, _ratio_thr, _lv))
            _levels["queue"] = max(_levels["queue"], _lv)

    # ---------- lock（按器官取 p95 与 max） ----------
    _lock = _sample.get("lock") or {}
    _lock_p95_thr = _num(_cfg_get(cfg, "M493126_LOCK_P95_MS", 1000.0)) or 1000.0
    _lock_max_thr = _num(_cfg_get(cfg, "M493126_LOCK_MAX_MS", 10000.0)) or 10000.0
    if isinstance(_lock, dict):
        for _organ, _d in _lock.items():
            if not isinstance(_d, dict):
                continue
            _cnt = _num(_d.get("count")) or 0.0
            _sum = _num(_d.get("sum_ms")) or 0.0
            _max = _num(_d.get("max_ms")) or 0.0
            if _cnt <= 0:
                continue
            _avg = _sum / _cnt
            _lv_avg = _level_over(_avg, _lock_p95_thr)
            if _lv_avg:
                _devs.append(_dev("lock", f"{_organ}:avg_ms", _avg,
                                  _lock_p95_thr, _lv_avg))
            _lv_max = _level_over(_max, _lock_max_thr)
            if _lv_max:
                _devs.append(_dev("lock", f"{_organ}:max_ms", _max,
                                  _lock_max_thr, _lv_max))
            _levels["lock"] = max(_levels["lock"], _lv_avg, _lv_max)

    # ---------- handler p95 ----------
    _p95 = _num(_sample.get("p95_ms"))
    _p95_thr = _num(_cfg_get(cfg, "M493126_P95_MS", 2000.0)) or 2000.0
    if _p95 is not None:
        _lv = _level_over(_p95, _p95_thr)
        if _lv:
            _devs.append(_dev("handler", "p95_ms", _p95, _p95_thr, _lv))
        _levels["handler"] = _lv

    # ---------- channel 成功率 ----------
    _ch = _sample.get("channel") or {}
    _ch_min = _num(_cfg_get(cfg, "M493126_CHANNEL_SUCCESS_MIN", 0.95)) or 0.95
    if isinstance(_ch, dict):
        _total = _num(_ch.get("total")) or 0.0
        _ok = _num(_ch.get("ok")) or 0.0
        if _total > 0:
            _rate = _ok / _total
            _lv = _level_under(_rate, _ch_min)
            if _lv:
                _devs.append(_dev("channel", "success_rate", _rate,
                                  _ch_min, _lv))
            _levels["channel"] = _lv

    return {
        "enabled": _enabled,
        "steady": not _devs,
        "deviations": _devs,
        "levels": _levels,
        "ts": _num(_sample.get("ts")),
        # 首版恒为空：无论开关如何，本评估器都不产生 action（动作版另立批）
        "actions": [],
    }
