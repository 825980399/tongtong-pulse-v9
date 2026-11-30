#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.32 刀3：活体 RSS 连续观测探针（独立进程，只读）。

按 ``--interval`` 秒采样活体进程的真实 RSS，写 ``--out``（jsonl），跑满
``--hours`` 后输出「连续 N 小时增幅」结论。供 493.32 刀3 锚点
「连续 2 小时增幅 < 500MB」使用 —— 用墙钟真测，不拿历史窗口凑数。

    python tools/m49332_rss_probe.py --hours 2 --interval 300 --out tmp/rss2h.jsonl
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc


def find_live_pid() -> int | None:
    try:
        import psutil
    except Exception as _e:
        silent_exc(_e, where="m49332_rss_probe.psutil", level="debug")
        return None
    for _p in psutil.process_iter(["pid", "cmdline"]):
        _cl = _p.info.get("cmdline") or []
        # 精确匹配参数文件名 main.py（沿用 conftest 的口径，避免子串误命中）
        if any(os.path.basename(str(_a)) == "main.py" for _a in _cl):
            return _p.info["pid"]
    return None


def rss_mb(pid: int | None) -> float | None:
    try:
        import psutil
        _p = psutil.Process(pid) if pid else psutil.Process()
        return round(_p.memory_info().rss / 1048576.0, 1)
    except Exception as _e:
        silent_exc(_e, where="m49332_rss_probe.rss", level="debug")
        return None


def analyze(path: str, hours: float, threshold: float = 500.0,
            since_ts: float = 0.0) -> dict:
    _rows = [json.loads(_l) for _l in open(path, encoding="utf-8") if _l.strip()]
    if since_ts > 0:
        _rows = [r for r in _rows if r["ts"] >= since_ts]
    if len(_rows) < 2:
        return {"error": "insufficient_samples", "count": len(_rows)}
    _span = (_rows[-1]["ts"] - _rows[0]["ts"]) / 3600.0
    _delta = round(_rows[-1]["rss_mb"] - _rows[0]["rss_mb"], 1)
    _peak = max(_r["rss_mb"] for _r in _rows)
    _trough = min(_r["rss_mb"] for _r in _rows)
    return {
        "samples": len(_rows), "pid": _rows[-1].get("pid"),
        "from": datetime.datetime.fromtimestamp(_rows[0]["ts"]).strftime(
            "%Y-%m-%d %H:%M:%S"),
        "to": datetime.datetime.fromtimestamp(_rows[-1]["ts"]).strftime(
            "%Y-%m-%d %H:%M:%S"),
        "span_hours": round(_span, 3),
        "rss_start_mb": _rows[0]["rss_mb"], "rss_end_mb": _rows[-1]["rss_mb"],
        "rss_delta_mb": _delta, "rss_peak_mb": _peak, "rss_trough_mb": _trough,
        "peak_to_trough_mb": round(_peak - _trough, 1),
        "threshold_mb": threshold,
        "span_ge_required": _span >= hours - 0.02,
        "under_threshold": abs(_delta) < threshold,
        "PASS": _span >= hours - 0.02 and _delta < threshold,
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.32 刀3 连续 RSS 观测")
    _ap.add_argument("--hours", type=float, default=2.0)
    _ap.add_argument("--interval", type=float, default=300.0)
    _ap.add_argument("--out", default="tmp/m49332_rss_2h.jsonl")
    _ap.add_argument("--threshold", type=float, default=500.0)
    _ap.add_argument("--analyze", action="store_true", help="只分析已有序列")
    _ap.add_argument("--since-ts", type=float, default=0.0,
                     help="连续窗口起点 epoch（>=0 时只统计该时刻之后的样本）")
    _ap.add_argument("--append", type=float, default=0.0,
                     help="续采 N 秒真实样本后退出（补足墙钟窗口，不补造假数据）")
    _ns = _ap.parse_args()
    if _ns.analyze:
        print(json.dumps(analyze(_ns.out, _ns.hours, _ns.threshold, _ns.since_ts),
                         ensure_ascii=False, indent=2))
        return 0
    if _ns.append > 0:
        _pid2 = find_live_pid()
        _end2 = time.time() + _ns.append
        with open(_ns.out, "a", encoding="utf-8") as _f:
            while time.time() < _end2:
                _v = rss_mb(_pid2)
                if _v is not None:
                    _f.write(json.dumps({"ts": time.time(), "pid": _pid2,
                                         "rss_mb": _v}) + "\n")
                    _f.flush()
                time.sleep(min(_ns.interval, max(1.0, _end2 - time.time())))
        print(json.dumps(analyze(_ns.out, _ns.hours, _ns.threshold, _ns.since_ts),
                         ensure_ascii=False, indent=2))
        return 0
    os.makedirs(os.path.dirname(_ns.out) or ".", exist_ok=True)
    _pid = find_live_pid()
    _t0 = time.time()
    _end = _t0 + _ns.hours * 3600.0
    with open(_ns.out, "w", encoding="utf-8") as _f:
        while time.time() < _end:
            _now = time.time()
            _v = rss_mb(_pid)
            if _v is not None:
                _f.write(json.dumps({"ts": _now, "pid": _pid, "rss_mb": _v}) + "\n")
                _f.flush()
            time.sleep(min(_ns.interval, max(1.0, _end - time.time())))
    print(json.dumps(analyze(_ns.out, _ns.hours, _ns.threshold),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
