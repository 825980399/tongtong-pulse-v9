#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.32 批四刀只读验收（真实 data/，一次给出报告所需的全部具体数字）。

    python tools/m49332_verify.py
    python tools/m49332_verify.py --out tmp/m49332_verify.json

只读：不改任何生产文件。刀3 的 2h 结论读 ``tmp/m49332_rss_2h.jsonl``
（由 ``tools/m49332_rss_probe.py --hours 2`` 用墙钟真测生成）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc


def dao1():
    import tools.m49331_daily_review as dr
    _s = dr.summary()
    _rows = [json.loads(_l) for _l in open(
        dr.review_path(_s["today"]), encoding="utf-8") if _l.strip()]
    return {
        "today": _s["today"], "today_rows": len(_rows),
        "today_error_rate": _s["days"].get(_s["today"], {}).get("error_rate"),
        "days_count": _s["days_count"],
        "streak_dates": _s["streak_dates"],
        "consecutive_under_5pct": _s["consecutive_under_5pct"],
        "next_expected_date": _s["next_expected_date"],
        "three_day_ok": _s["three_day_ok"],
        "future_dates_ignored": _s["future_dates_ignored"],
        "gate_today_ok": (len(_rows) >= 10
                          and _s["days"].get(_s["today"], {}).get("error_rate") is not None
                          and _s["days"][_s["today"]]["error_rate"] < 0.05),
    }


def dao2():
    from nucleus.self_index import shadow_reinit as sr
    _p = os.path.join("data", "monitor", "self_query_shadow.jsonl")
    _rows = sr.read_rows(_p)
    _h = json.load(open(os.path.join("data", "monitor", "health_snapshot.json"),
                        encoding="utf-8"))
    # 活体 proc_gen 取 top_types 最新快照的 proc_gen（health_snapshot 顶层也有）
    _live = _h.get("proc_gen")
    if not _live:
        import glob
        _ps = sorted(glob.glob(os.path.join("data", "reports", "memory",
                                            "top_types_*.json")))
        if _ps:
            try:
                _live = json.load(open(_ps[-1], encoding="utf-8")).get("proc_gen")
            except Exception as _e:
                silent_exc(_e, where="m49332_verify.dao2.proc_gen", level="debug")
    _prod = [r for r in _rows if sr.is_production_shadow(r)]
    _live_rows = [r for r in _prod
                  if (r.get("proc_gen_live") or r.get("proc_gen")) == _live]
    _tagged = {k: sum(1 for r in _rows if sr.classify_origin(r) == k)
               for k in ("live", "live_legacy", "synthetic", "replay",
                         "startup_reinit", "test", "unknown")}
    _g = sr.daily_growth(_p)
    return {
        "shadow_total_rows": len(_rows),
        "live_proc_gen": _live,
        "production_rows": len(_prod),
        "live_rows_matching_current_pid": len(_live_rows),
        "origin_counts": {k: v for k, v in _tagged.items() if v},
        "daily_growth": _g,
        "gate_ok": len(_live_rows) >= 1,
    }


def dao3():
    import tools.memory_growth_analyzer as mga
    _h = json.load(open(os.path.join("data", "monitor", "health_snapshot.json"),
                        encoding="utf-8"))
    _gen = _h.get("proc_gen")
    if not _gen:
        import glob
        _ps = sorted(glob.glob(os.path.join("data", "reports", "memory",
                                            "top_types_*.json")))
        if _ps:
            _gen = json.load(open(_ps[-1], encoding="utf-8")).get("proc_gen")
    _hold = mga.holder_attribution(_gen or "")
    _win = mga.telemetry_windows("", 2.0)
    _rss = {"status": "not_yet_2h"}
    _p = os.path.join("tmp", "m49332_rss_2h.jsonl")
    if os.path.isfile(_p):
        import tools.m49332_rss_probe as rp
        _rss = rp.analyze(_p, 2.0)
    _np = os.path.join("tmp", "m49332_native.json")
    _native = {}
    if os.path.isfile(_np):
        _native = json.load(open(_np, encoding="utf-8"))
    _ab = {}
    _ap = os.path.join("tmp", "m49332_ab.json")
    if os.path.isfile(_ap):
        _ab = json.load(open(_ap, encoding="utf-8"))
    return {
        "current_proc_gen": _gen,
        "health_memory": _h.get("memory"),
        "telemetry_2h_windows": {k: _win.get(k) for k in
                                 ("samples", "total_span_hours", "windows",
                                  "mean_delta_mb", "n_over_500mb",
                                  "latest_window", "worst_window", "verdict")},
        "holder_verdict": _hold.get("verdict"),
        "holder_measurement_scope": _hold.get("measurement_scope"),
        "native_probe": {
            "scope": _native.get("scope"),
            "real_nodes": _native.get("real_nodes"),
            "tracemalloc_current_mb": _native.get("tracemalloc_current_mb"),
            "gc_shallow_coverage_pct": _native.get("gc_shallow_coverage_pct"),
            "pyarrow_native_delta_mb": _native.get("pyarrow_native_delta_mb"),
            "top_allocation_sites": _native.get("top_allocation_sites", [])[:5],
        },
        "streaming_fix_ab": {
            "nodes": _ab.get("nodes"),
            "old_peak_mb": _ab.get("old_buffered_write", {}).get("peak_mb"),
            "new_peak_mb": _ab.get("new_streaming_write", {}).get("peak_mb"),
            "output_identical": _ab.get("output_identical"),
            "peak_reduction_pct": _ab.get("peak_reduction_pct"),
        },
        "rss_2h_probe": _rss,
        "gate_ok": bool(_native.get("top_allocation_sites")),
    }


def dao4():
    _p = os.path.join("data", "monitor", "eval_samples_49322.jsonl")
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    _sel = [r for r in _rows if r["id"].startswith("13_")
            or r["id"].startswith("14_")
            or r["id"] in ("g1024", "g1025", "g1026", "g1027")]
    _echo = [r["id"] for r in _sel
             if "你问『" in (r.get("actual_answer") or "")
             or "你追问『" in (r.get("actual_answer") or "")]
    _sep = [r["id"] for r in _sel if "——" in (r.get("actual_answer") or "")]
    _bodies = set((r["actual_answer"] or "").split("——", 1)[-1] for r in _sel)
    _gold = [r for r in _sel if r.get("gold")]
    return {
        "rows": len(_sel),
        "echo_rows": len(_echo), "echo_ids": _echo,
        "separator_rows": len(_sep),
        "raw_unique": len(set((r["actual_answer"] or "") for r in _sel)),
        "body_unique": len(_bodies),
        "distinct_organs": len(set(r.get("expected_organ") for r in _sel)),
        "gold": len(_gold),
        "gold_wrong": [r["id"] for r in _gold if not r.get("labeled_correct")],
        "gate_ok": not _echo,
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.32 四刀只读验收")
    _ap.add_argument("--out", default="")
    _ns = _ap.parse_args()
    _r = {"dao1_daily_review": dao1(), "dao2_live_shadow": dao2(),
          "dao3_memory": dao3(), "dao4_no_echo": dao4()}
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    if _ns.out:
        os.makedirs(os.path.dirname(_ns.out) or ".", exist_ok=True)
        with open(_ns.out, "w", encoding="utf-8") as _f:
            json.dump(_r, _f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
