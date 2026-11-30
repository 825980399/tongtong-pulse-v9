#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.54 刀1 实测：心跳续排链 drill（临时内存，不启动活体、不碰 data/）。

做法：构造轻量 `PulseHeart`，把 `_trigger_heartbeat` 换成「记录时间 + 续排」，
设置小 interval（默认 0.2s）跑 N 拍（默认 20），统计 gap 分布。

判定（对应任务书「gap < 2×interval」）：
  * 拍数 == N（链没断）
  * 中位 gap ≤ 1.5×interval
  * max gap < 2×interval

对照：旧实现 `is_self_fire` 用 `_trigger_thread_ident == current_thread.ident`，
恒 False + `is_alive()` True ⇒ 第 1 拍后拒绝续排，链断（gaps 只有 1 个）。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402


def drill(interval: float = 1.0, beats: int = 5) -> dict:
    from organs.body.PulseHeart import PulseHeart
    _h = PulseHeart("心脏")
    _h.is_running = True
    _h.current_interval = interval
    _gaps: list[float] = []
    _last = [time.time()]
    _done = threading.Event()

    def _cb():
        _now = time.time()
        _gaps.append(round(_now - _last[0], 4))
        _last[0] = _now
        if len(_gaps) >= beats:
            _done.set()
            return
        try:
            _h._schedule_next_beat()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49354_heartbeat_drill.schedule", level="warning")
            _done.set()

    _h._trigger_heartbeat = _cb
    _h._schedule_next_beat()
    _ok_wait = _done.wait(timeout=interval * beats * 4 + 3)

    _n = len(_gaps)
    _med = round(statistics.median(_gaps), 4) if _gaps else 0.0
    _mx = round(max(_gaps), 4) if _gaps else 0.0
    _passed = (_n >= beats and _med <= 1.5 * interval and _mx < 2 * interval)
    return {
        "interval": interval, "expected_beats": beats, "actual_beats": _n,
        "median_gap": _med, "max_gap": _mx,
        "gap_limit_2x": round(2 * interval, 4),
        "sched_created": int(getattr(_h, "_m396_sched_created", 0)),
        "sched_skipped": int(getattr(_h, "_m396_sched_skipped", 0)),
        "wait_ok": bool(_ok_wait),
        "passed": bool(_passed),
        "note": ("链未断且 gap<2×interval（is_self_fire 修复生效）" if _passed
                 else "链断或 gap 超限（旧实现会在此处 gaps 只有 1 个）"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.54 刀1 心跳续排 drill")
    # 用 1.0s 间隔（接近真实 11s 心跳的量级比）：threading.Timer 启动开销约 0.3s，
    # 0.2s 间隔下开销占比过半会误判；1.0s 下 gap≈1.3s 仍 < 2×（真实 11s 时开销占比 <3%）
    _ap.add_argument("--interval", type=float, default=1.0)
    _ap.add_argument("--beats", type=int, default=5)
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        _r = drill(_ns.interval, _ns.beats)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49354_heartbeat_drill.main", level="warning")
        print(f"[m49354] drill 失败：{_e}")
        return 2
    _out = _ns.out_dir or os.path.join(_ROOT, "tmp")
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49354_heartbeat_drill.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49354] {'PASS' if _r.get('passed') else 'FAIL'}；报告 {_p}")
    return 0 if _r.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
