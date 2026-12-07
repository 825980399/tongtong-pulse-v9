#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.245 内存归因报告（只读）：--probe（364/365 产物）或 --light（229 采样）。

输出：样本/跨度、warmup 剔除后的稳态斜率（阈值 10MB/min，沿用 364）、
verdict（leak_suspect / stable，不自造第三档）、RSS 峰谷/回落、top-5 类型增长、
pid 切换/断档、可选的 pulse.log「全量保存完成」后 RSS 回落对照。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
THRESHOLD = 10.0


def warn(msg: str) -> None:
    sys.stderr.write(f"[mem_report][WARNING] {msg}\n")


def _ts(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return datetime.fromisoformat(str(v)).timestamp()
    except Exception as _e:
        warn(f"时间戳解析失败 {v}: {type(_e).__name__}")
        return 0.0


def _slope(points) -> float:
    _pts = [(float(x), float(y)) for x, y in points if y is not None and float(y) > 0]
    if len(_pts) < 2:
        return 0.0
    _n = float(len(_pts))
    _mx = sum(p[0] for p in _pts) / _n
    _my = sum(p[1] for p in _pts) / _n
    _num = sum((x - _mx) * (y - _my) for x, y in _pts)
    _den = sum((x - _mx) ** 2 for x, _ in _pts)
    if _den <= 0:
        return 0.0
    return round((_num / _den) * 60.0, 2)


def _load(path: str):
    """返回 (rows, is_doc)。兼容单 JSON 文档与 JSONL。"""
    try:
        text = open(path, encoding="utf-8").read().strip()
    except Exception as _e:
        warn(f"读取失败 {path}: {type(_e).__name__}")
        return [], False
    if not text:
        return [], False
    if "\n" not in text:
        try:
            _doc = json.loads(text)
            if isinstance(_doc, dict) and isinstance(_doc.get("samples"), list):
                return _doc["samples"], True
        except Exception as _e:
            warn(f"单文档解析失败，按 JSONL 处理: {type(_e).__name__}")
    _rows = []
    for _ln in text.splitlines():
        _ln = _ln.strip()
        if not _ln:
            continue
        try:
            _rows.append(json.loads(_ln))
        except Exception as _e:
            warn(f"JSONL 行解析失败: {type(_e).__name__}")
            continue
    return _rows, False


def _normalize(rows, source: str, warmup: float):
    _samples, _events, _pids, _all_types = [], [], [], []
    _t0 = None
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("event"):
            _events.append(r)
            continue
        _t = _ts(r.get("ts"))
        if not _t:
            continue
        if _t0 is None:
            _t0 = _t
        _rss_mb = r.get("rss_mb")
        if _rss_mb is None and r.get("rss") is not None:
            _rss_mb = float(r["rss"]) / 1024.0 / 1024.0
        if _rss_mb is None:
            continue
        _samples.append({"ts": _t, "rss_mb": float(_rss_mb),
                         "pid": r.get("pid"),
                         "in_warmup": bool(r.get("in_warmup", False)) or
                         (warmup > 0 and (_t - _t0) < warmup)})
        _pids.append(r.get("pid"))
        if r.get("all_types"):
            _all_types.append(r["all_types"])
    return _samples, _events, _pids, _all_types


def _falls(samples):
    _n = 0
    for i in range(1, len(samples)):
        if samples[i]["rss_mb"] < samples[i - 1]["rss_mb"] - 50.0:
            _n += 1
    return _n


def _peak_interval(samples):
    _peaks = []
    for i in range(1, len(samples) - 1):
        _a, _b, _c = samples[i - 1]["rss_mb"], samples[i]["rss_mb"], samples[i + 1]["rss_mb"]
        if _b > _a and _b > _c:
            _peaks.append(samples[i]["ts"])
    if len(_peaks) < 2:
        return None
    _d = sorted(_peaks[i] - _peaks[i - 1] for i in range(1, len(_peaks)))
    return round(_d[len(_d) // 2], 1)


def _type_growth(all_types):
    if len(all_types) < 2:
        return []
    _a, _b = all_types[0], all_types[-1]
    _diff = [(k, int(_b.get(k, 0)) - int(_a.get(k, 0))) for k in set(_a) | set(_b)]
    _diff = [d for d in _diff if d[1] > 0]
    _diff.sort(key=lambda x: -x[1])
    return [[k, v] for k, v in _diff[:5]]


def _infer_gaps(samples, events):
    _gaps = [e for e in events if e.get("event") == "gap"]
    if _gaps:
        return _gaps
    _out = []
    for i in range(1, len(samples)):
        _d = samples[i]["ts"] - samples[i - 1]["ts"]
        if _d > 180.0:
            _out.append({"event": "gap", "seconds": round(_d, 1)})
    return _out


def _pid_switches(samples, events):
    _sw = [e for e in events if e.get("event") == "pid_switch"]
    if _sw:
        return _sw
    _out = []
    _pids = [s.get("pid") for s in samples]
    for i in range(1, len(_pids)):
        if _pids[i] and _pids[i - 1] and _pids[i] != _pids[i - 1]:
            _out.append({"event": "pid_switch", "from": _pids[i - 1], "to": _pids[i]})
    return _out


def _save_correlation(samples, pulse_log):
    if not samples or not os.path.isfile(pulse_log):
        return []
    try:
        _lines = open(pulse_log, encoding="utf-8", errors="ignore").read().splitlines()
    except Exception as _e:
        warn(f"读 pulse.log 失败: {type(_e).__name__}")
        return []
    _pat = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d).*全量保存完成")
    _out = []
    for _ln in _lines[-5000:]:
        _m = _pat.search(_ln)
        if not _m:
            continue
        _t = _ts(_m.group(1).replace(" ", "T"))
        _before = [s for s in samples if s["ts"] <= _t]
        _after = [s for s in samples if s["ts"] >= _t]
        if not _before or not _after:
            continue
        _out.append({"save_ts": _m.group(1),
                     "before_mb": round(_before[-1]["rss_mb"], 1),
                     "after_mb": round(_after[0]["rss_mb"], 1),
                     "drop_mb": round(_before[-1]["rss_mb"] - _after[0]["rss_mb"], 1)})
    return _out[-5:]


def build(args) -> dict:
    _rows, _is_doc = _load(args.probe or args.light)
    _source = "probe" if args.probe else "light"
    _samples, _events, _pids, _types = _normalize(_rows, _source, args.warmup)
    _steady = [s for s in _samples if not s["in_warmup"]] or _samples
    _slope_val = _slope([(s["ts"], s["rss_mb"]) for s in _steady])
    _vals = [s["rss_mb"] for s in _samples]
    _gaps = _infer_gaps(_samples, _events)
    _sw = _pid_switches(_samples, _events)
    _doc = {
        "source": _source, "path": args.probe or args.light,
        "samples": len(_samples), "steady_samples": len(_steady),
        "span_sec": (round(_samples[-1]["ts"] - _samples[0]["ts"], 1)
                     if len(_samples) > 1 else 0.0),
        "slope_mb_per_min": _slope_val, "threshold_mb_per_min": THRESHOLD,
        "verdict": "leak_suspect" if _slope_val > THRESHOLD else "stable",
        "rss_mb": {"min": round(min(_vals), 1), "max": round(max(_vals), 1),
                   "amplitude": round(max(_vals) - min(_vals), 1),
                   "falls": _falls(_samples),
                   "peak_interval_sec": _peak_interval(_samples)} if _vals else {},
        "pid_switches": len(_sw), "gaps": _gaps,
        "top_growth": _type_growth(_types),
        "save_correlation": _save_correlation(_samples, args.pulse_log),
    }
    return _doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="493.245 内存归因报告（只读）")
    ap.add_argument("--probe", help="364/365 探针产物（*.jsonl 或单 JSON 文档）")
    ap.add_argument("--light", help="229 外部采样 *.jsonl")
    ap.add_argument("--warmup", type=float, default=0.0, help="light 前 N 秒剔除（默认 0）")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--pulse-log", default=os.path.join(ROOT, "logs", "pulse.log"))
    args = ap.parse_args(argv)
    if bool(args.probe) == bool(args.light):
        warn("必须且只能给 --probe 或 --light")
        return 2
    _doc = build(args)
    if args.json:
        print(json.dumps(_doc, ensure_ascii=False, indent=1))
    else:
        print("[MEM] source=%s samples=%d steady=%d span=%.1fs path=%s"
              % (_doc["source"], _doc["samples"], _doc["steady_samples"],
                 _doc["span_sec"], _doc["path"]))
        print("[MEM] slope=%.2f MB/min threshold=%.1f verdict=%s"
              % (_doc["slope_mb_per_min"], _doc["threshold_mb_per_min"],
                 _doc["verdict"]))
        if _doc["rss_mb"]:
            _r = _doc["rss_mb"]
            print("[MEM] rss_mb min=%.1f max=%.1f amplitude=%.1f falls=%d peak_interval=%s"
                  % (_r["min"], _r["max"], _r["amplitude"], _r["falls"],
                     _r["peak_interval_sec"]))
        print("[MEM] pid_switches=%d gaps=%d" % (_doc["pid_switches"], len(_doc["gaps"])))
        if _doc["top_growth"]:
            print("[MEM] top_growth=%s" % _doc["top_growth"][:5])
        if _doc["save_correlation"]:
            print("[MEM] save_correlation=%s" % _doc["save_correlation"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as _e_top:
        warn(f"未预期异常: {type(_e_top).__name__}")
        sys.exit(0)
