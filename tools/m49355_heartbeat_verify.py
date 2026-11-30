#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.55 刀4-1：心跳 30 分钟验证（**只读日志**，不启动活体、不写 data/）。

小林重启后跑：`python -X utf8 tools/m49355_heartbeat_verify.py`
即知「493.54 的 is_self_fire 修复是否真的让心跳回到 ~11-14s」。

判定（默认 30 分钟窗口）：
  * 有 `[493.54] beat 分段耗时` 行（每拍一条）→ 用时间戳算逐拍 gap；
    次选 `heartbeat_rescue_pending ... gap=Xs > 2×Ys` 行 → 直接数超阈次数；
  * **PASS**：窗口内超阈（gap > 2×interval）0 次，且 gap 中位 ≤ 1.5×interval，
    且 std(gap) < 2.0s（秒级日志精度，std 只作辅助）；
  * **FAIL**：超阈 ≥1 次或中位明显偏大（仍 30s+ → 修复未生效）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_LOG = os.path.join(_ROOT, "logs", "pulse.log")
_OUT_DIR = os.path.join(_ROOT, "tmp")

_TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
_BEAT_SEG_RE = re.compile(r"\[493\.54\] beat 分段耗时")
_GAP_RE = re.compile(r"heartbeat_rescue_pending.*?gap=([\d.]+)s\s*>\s*2×([\d.]+)s")
_RECOVER_RE = re.compile(r"\[396链\] 续链已确认生效.*?([\d.]+)s 内恢复")


def _parse_ts(s: str) -> float | None:
    try:
        import time as _t
        return _t.mktime(_t.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_heartbeat_verify.ts", level="debug")
        return None


def verify(minutes: float = 30.0, interval: float = 13.5,
           log_path: str | None = None) -> dict:
    _p = log_path or _LOG
    if not os.path.isfile(_p):
        return {"passed": False, "reason": "log_missing", "log": _p}
    _beats: list[float] = []
    _gaps_over: list[tuple[float, float]] = []
    _rescues: list[float] = []
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _m = _TS_RE.match(_l)
                if not _m:
                    continue
                _ts = _parse_ts(_m.group(1))
                if _ts is None:
                    continue
                if _BEAT_SEG_RE.search(_l):
                    _beats.append(_ts)
                _gm = _GAP_RE.search(_l)
                if _gm:
                    _gaps_over.append((_ts, float(_gm.group(1))))
                _rm = _RECOVER_RE.search(_l)
                if _rm:
                    _rescues.append(float(_rm.group(1)))
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_heartbeat_verify.read", level="warning")
        return {"passed": False, "reason": "log_read_error", "detail": str(_e)}
    # ★窗口过滤要同时作用于 beat 行与 rescue 行，否则会把**历史**救援记录算进当前窗口
    _t_min = (_beats[-1] - minutes * 60) if _beats else None
    if _t_min is not None:
        _beats = [t for t in _beats if t >= _t_min]
        _gaps_over = [g for (_ts, g) in _gaps_over if _ts >= _t_min]
    else:
        _gaps_over = [g for (_ts, g) in _gaps_over]
    _gaps = [round(_beats[i] - _beats[i - 1], 2) for i in range(1, len(_beats))]
    _gaps = [g for g in _gaps if g > 0]
    _med = round(statistics.median(_gaps), 2) if _gaps else None
    _std = round(statistics.pstdev(_gaps), 2) if len(_gaps) >= 2 else None
    _over = sum(1 for g in _gaps if g > 2 * interval) + len(_gaps_over)
    _passed = bool(_gaps) and _med is not None and _med <= 1.5 * interval and _over == 0
    if not _gaps and not _gaps_over:
        _reason = ("无 493.54 心跳行：可能未重启 / debug 未落盘 / 窗口内无心跳"
                   f"（日志 {os.path.relpath(_p, _ROOT)}）")
    elif _passed:
        _reason = (f"窗口 {minutes:.0f} 分钟：{len(_gaps)} 拍，中位 gap {_med}s（≤{1.5 * interval:.1f}s），"
                   f"超阈 0 次")
    else:
        _reason = (f"窗口 {minutes:.0f} 分钟：{len(_gaps)} 拍，中位 gap {_med}s，"
                   f"超阈 {_over} 次（gap>2×{interval}s）⇒ 修复未生效或节拍仍抖")
    return {"passed": _passed, "log": os.path.relpath(_p, _ROOT),
            "window_minutes": minutes, "interval_assumed": interval,
            "beats": len(_gaps) + (1 if _gaps else 0), "gaps": len(_gaps),
            "median_gap": _med, "std_gap": _std, "gap_limit_2x": round(2 * interval, 2),
            "over_limit": _over, "rescue_recover_sec": _rescues[-5:],
            "reason": _reason}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.55 心跳 30 分钟验证（只读）")
    _ap.add_argument("--minutes", type=float, default=30.0)
    _ap.add_argument("--interval", type=float, default=13.5,
                     help="当前心跳间隔（日志 2×13.5s 同源；未知用 13.5）")
    _ap.add_argument("--log", default="", help="日志路径（缺省 logs/pulse.log）")
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        _r = verify(_ns.minutes, _ns.interval, _ns.log or None)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_heartbeat_verify.main", level="warning")
        print(f"[m49355] 验证失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49355_heartbeat_verify.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49355] {'PASS' if _r.get('passed') else 'FAIL'}；报告 {_p}")
    return 0 if _r.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
