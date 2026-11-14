#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.33 刀2：L2 背压 / 锁等待 连续观测探针（独立进程，只读）。

每 ``--interval`` 秒读活体自建的 ``data/monitor/health_snapshot.json`` 与
``data/runtime_state.json``，写 ``--out``（jsonl），跑满 ``--hours`` 后给结论。

★诚实设计（针对「rejected 增量=0」可能被轻易造假）：
  1. 记录 ``proc_gen``：窗口内若发生重启，计数会清零 ⇒ 判 FAIL（不可用重启刷零）；
  2. 记录 ``published/emitted`` 等**流量指标**：窗口内必须有真实 L2 派发量，
     否则「零拒绝」只是「没流量」，判 no_traffic 而非 PASS；
  3. 同时记录 ``overflow_allowed``（超限放行），避免只压拒绝数却放大超限；
  4. 锁等待取 runtime_metrics 的真实 ms 口径，报告 max/avg，要求 <1000ms。

    python tools/m49333_l2_probe.py --hours 2 --interval 60 --out tmp/l2_2h.jsonl
    python tools/m49333_l2_probe.py --analyze --hours 2 --out tmp/l2_2h.jsonl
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

_HEALTH = os.path.join("data", "monitor", "health_snapshot.json")
_RUNTIME = os.path.join("data", "runtime_state.json")


def sample() -> dict:
    _out = {"ts": time.time()}
    try:
        _h = json.load(open(_HEALTH, encoding="utf-8"))
        _bp = (_h.get("backpressure") or {}).get("L2") or {}
        _out.update({
            "proc_gen": _h.get("proc_gen"),
            "beat_count": _h.get("beat_count"),
            "l2_rejected": _bp.get("rejected"),
            "l2_overflow_allowed": _bp.get("overflow_allowed"),
            "l2_queue_depth": _bp.get("queue_depth"),
            "l2_limit": _bp.get("limit"),
            "l2_last_reject_ts": _bp.get("last_reject_ts"),
            "published": (_h.get("info_field") or {}).get("published"),
            "matched": (_h.get("info_field") or {}).get("matched"),
            "emitted": (_h.get("pulse") or {}).get("emitted"),
            "completed": (_h.get("pulse") or {}).get("completed"),
            # 493.33 刀2：真实「每器官串行锁」单次最大等待（ms）。
            # 活体跑修复前代码时该键为 None ⇒ 不得据此声称 <1s（诚实降级）。
            "organ_lock_wait_max_ms": (_h.get("organ_lock_wait") or {}).get(
                "max_ms_overall"),
        })
    except Exception as _e:
        silent_exc(_e, where="m49333_l2_probe.sample.health", level="debug")
    try:
        _r = (json.load(open(_RUNTIME, encoding="utf-8"))
              .get("runtime_metrics") or {})
        _out.update({
            "lock_wait_total_ms": _r.get("lock_wait_total_ms"),
            "lock_wait_count": _r.get("lock_wait_count"),
            "lock_wait_avg_ms": _r.get("lock_wait_avg_ms"),
        })
    except Exception as _e:
        silent_exc(_e, where="m49333_l2_probe.sample.runtime", level="debug")
    return _out


def _num(v):
    return v if isinstance(v, (int, float)) else None


def analyze(path: str, hours: float) -> dict:
    _rows = [json.loads(_l) for _l in open(path, encoding="utf-8") if _l.strip()]
    if len(_rows) < 2:
        return {"error": "insufficient_samples", "count": len(_rows)}
    _a, _z = _rows[0], _rows[-1]
    _span = (_z["ts"] - _a["ts"]) / 3600.0
    _gens = {r.get("proc_gen") for r in _rows}
    _d_rej = ((_num(_z.get("l2_rejected")) or 0)
              - (_num(_a.get("l2_rejected")) or 0))
    _d_ovf = ((_num(_z.get("l2_overflow_allowed")) or 0)
              - (_num(_a.get("l2_overflow_allowed")) or 0))
    # 每样本相邻增量取最大值，可捕捉「窗口内拒绝过又清零」的情况
    _per_step = [((_num(_rows[i + 1].get("l2_rejected")) or 0)
                  - (_num(_rows[i].get("l2_rejected")) or 0))
                 for i in range(len(_rows) - 1)]
    _traffic = ((_num(_z.get("published")) or 0)
                - (_num(_a.get("published")) or 0))
    _max_rej_step = max(_per_step) if _per_step else 0
    _waits = [_num(r.get("lock_wait_avg_ms")) for r in _rows
              if _num(r.get("lock_wait_avg_ms")) is not None]
    _max_wait = max(_waits) if _waits else None
    _organ = [_num(r.get("organ_lock_wait_max_ms")) for r in _rows
              if _num(r.get("organ_lock_wait_max_ms")) is not None]
    _organ_max = max(_organ) if _organ else None
    _span_ok = _span >= hours - 0.02
    _no_restart = len(_gens) == 1 and None not in _gens
    _has_traffic = _traffic > 0
    _zero_reject = _d_rej == 0 and _max_rej_step <= 0
    _lock_ok = _max_wait is not None and _max_wait < 1000.0
    # 真正的器官锁指标只有活体加载新代码后才有；缺失时如实标 unavailable，
    # 不拿 runtime_metrics 的均值冒充「单次最大等待」。
    _organ_ok = (_organ_max is not None and _organ_max < 1000.0)
    return {
        "samples": len(_rows),
        "from": datetime.datetime.fromtimestamp(_a["ts"]).strftime("%Y-%m-%d %H:%M:%S"),
        "to": datetime.datetime.fromtimestamp(_z["ts"]).strftime("%Y-%m-%d %H:%M:%S"),
        "span_hours": round(_span, 3),
        "proc_gens": sorted(str(g) for g in _gens),
        "l2_rejected_start": _a.get("l2_rejected"),
        "l2_rejected_end": _z.get("l2_rejected"),
        "l2_rejected_delta": _d_rej,
        "l2_rejected_max_step": _max_rej_step,
        "l2_overflow_allowed_delta": _d_ovf,
        "published_delta": _traffic,
        "lock_wait_avg_ms_max": _max_wait,
        "organ_lock_wait_max_ms": _organ_max,
        "organ_lock_wait_status": ("measured" if _organ_max is not None
                                   else "unavailable_pre_fix_live_process"),
        "checks": {
            "span_ge_2h": _span_ok,
            "no_restart_in_window": _no_restart,
            "real_traffic_in_window": _has_traffic,
            "zero_l2_rejections": _zero_reject,
            "lock_wait_under_1s": _lock_ok,
            "organ_lock_wait_under_1s": (_organ_ok if _organ_max is not None
                                         else None),
        },
        "PASS": bool(_span_ok and _no_restart and _has_traffic
                     and _zero_reject and _lock_ok),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.33 刀2 L2 背压连续观测")
    _ap.add_argument("--hours", type=float, default=2.0)
    _ap.add_argument("--interval", type=float, default=60.0)
    _ap.add_argument("--out", default="tmp/m49333_l2_2h.jsonl")
    _ap.add_argument("--analyze", action="store_true")
    _ap.add_argument("--once", action="store_true", help="只采一份并打印")
    _ns = _ap.parse_args()
    if _ns.analyze:
        print(json.dumps(analyze(_ns.out, _ns.hours), ensure_ascii=False, indent=2))
        return 0
    if _ns.once:
        print(json.dumps(sample(), ensure_ascii=False, indent=2))
        return 0
    os.makedirs(os.path.dirname(_ns.out) or ".", exist_ok=True)
    _end = time.time() + _ns.hours * 3600.0
    with open(_ns.out, "w", encoding="utf-8") as _f:
        while time.time() < _end:
            _f.write(json.dumps(sample(), ensure_ascii=False) + "\n")
            _f.flush()
            time.sleep(min(_ns.interval, max(1.0, _end - time.time())))
    print(json.dumps(analyze(_ns.out, _ns.hours), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
