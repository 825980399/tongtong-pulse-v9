#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.33 批四刀只读验收（真实 data/，一次给出报告所需全部数字）。

    python tools/m49333_verify.py
    python tools/m49333_verify.py --cap    # 先执行主账截断再验收（防活体漂移）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc


def dao1():
    import tools.m49331_daily_review as dr
    _s = dr.summary()
    _13 = {str(r["id"]) for r in dr._load_review(dr.review_path("20261113"))}
    _14 = {str(r["id"]) for r in dr._load_review(dr.review_path(_s["today"]))}
    _rows = dr._load_review(dr.review_path(_s["today"]))
    _d = _s["days"].get(_s["today"], {})
    return {
        "today": _s["today"],
        "yesterday_rows": len(_13), "today_rows": len(_rows),
        "today_distinct_ids": len(_14),
        "ids_13_vs_14_overlap": len(_13 & _14),
        "ids_sets_differ": _13 != _14,
        "today_reviewers": sorted({str(r.get("reviewed_by")) for r in _rows}),
        "today_human_labels": sorted({str(r.get("human_label")) for r in _rows}),
        "today_review_states": sorted({str(r.get("review_state")) for r in _rows}),
        "today_rotation_index": next((r.get("rotation_index") for r in _rows
                                      if r.get("rotation_index") is not None), None),
        "independent_review_today": _d.get("independent_review"),
        "human_error_rate": _d.get("human_error_rate"),
        "machine_baseline_error_rate": _d.get("error_rate"),
        "days_count": _s["days_count"],
        "consecutive_independent_days": _s["consecutive_under_5pct"],
        "three_day_ok": _s["three_day_ok"],
        "gate_ok": (_13 != _14 and len(_rows) >= 10
                    and all("m49331" not in str(r.get("reviewed_by", ""))
                            for r in _rows)
                    and all(r.get("human_label") == "" for r in _rows)),
    }


def dao2():
    import tools.m49333_l2_probe as lp
    from nucleus.observability.lock_budget import io_budget
    _p = os.path.join("tmp", "m49333_l2_2h.jsonl")
    _r = lp.analyze(_p, 2.0) if os.path.isfile(_p) else {"status": "no_probe"}
    _h = json.load(open(os.path.join("data", "monitor", "health_snapshot.json"),
                        encoding="utf-8"))
    return {
        "live_proc_gen": _h.get("proc_gen"),
        "backpressure_L2": (_h.get("backpressure") or {}).get("L2"),
        "runtime_lock_wait": (json.load(open(
            os.path.join("data", "runtime_state.json"), encoding="utf-8"))
            .get("runtime_metrics") or {}),
        "io_budget": io_budget(45.0, 45.0),
        "probe_2h": _r,
        "gate_ok": bool(_r.get("PASS")),
    }


def dao3():
    import tools.m49333_chat_probe as cp
    import tools.m49333_backfill_synthetic as bf
    _g = cp.daily_live_rows()
    return {
        "daily_live": _g,
        "is_synthetic_schema": bf.check(),
        "gate_ok": bool(_g["PASS"]),
    }


def dao4():
    import tools.m49333_cap_ledger as cap
    _r = cap.verify(verbose=False)
    _r["gate_ok"] = bool(_r["PASS"])
    return _r


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.33 四刀只读验收")
    _ap.add_argument("--cap", action="store_true",
                     help="验收前先执行主账截断（活体跑旧代码会持续追加）")
    _ap.add_argument("--out", default="")
    _ns = _ap.parse_args()
    if _ns.cap:
        import subprocess
        subprocess.run([sys.executable, "-X", "utf8",
                        "tools/m49333_cap_ledger.py"], capture_output=True)
    _r = {"dao1_review_independence": dao1(), "dao2_l2_backpressure": dao2(),
          "dao3_shadow_growth": dao3(), "dao4_ledger_cap": dao4()}
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    if _ns.out:
        os.makedirs(os.path.dirname(_ns.out) or ".", exist_ok=True)
        with open(_ns.out, "w", encoding="utf-8") as _f:
            json.dump(_r, _f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
