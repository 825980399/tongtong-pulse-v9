#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.59 刀2：gate5 当前基准（判 8.79× 是历史尾部还是当前仍慢）。

做法（**不重启、不碰生产代码**）：
  1. 从 `self_query_shadow.jsonl` 取 strict live 行（`origin=="live"` 且
     `source_path=="cortex"`）的 query 与耗时；
  2. 把这批 query 在**当前进程**重放（`self_query_fastpath_explain`），
     得到「当前代码」的耗时分布；
  3. 统计 shadow 里**今天**（ts>=今日 0 点）的 live 行数量，看 11-17 有没有 live 样本；
  4. 判定：
     * 当前重放 p95 ≤ 2× 参照离线（默认 44.4ms，烛微实测）→ **历史尾部，不阻塞**；
     * 否则 → **当前仍慢**，需要攒批给 fastpath 加 queue/compute/GC 分段。

诚实边界：本工具**不能跨进程往活体投递 query**。活体在长跑，路灯不重启、
不改生产代码，所以只能做「当前代码重放 + 活体 shadow 新行观测」；
`live_now` 一行以 shadow 实际新增为准，不用历史值冒充当前。

用法：
    python -X utf8 tools/m49359_gate5_bench.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_SHADOW = os.path.join(_ROOT, "data", "monitor", "self_query_shadow.jsonl")
_OUT_DIR = os.path.join(_ROOT, "tmp")
_OFFLINE_REF_MS = 44.4          # 烛微 493.59 实测「同 query 离线重放 p95」


def _jsonl(path: str) -> list[dict]:
    _out: list[dict] = []
    if not os.path.isfile(path):
        return _out
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49359_gate5_bench.jsonl", level="debug")
                    continue
                if isinstance(_r, dict):
                    _out.append(_r)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49359_gate5_bench.read", level="warning")
    return _out


def _p(vals: list, q: float) -> float | None:
    if not vals:
        return None
    _v = sorted(vals)
    return round(float(_v[min(len(_v) - 1, int(len(_v) * q))]), 1)


def _day_str(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(ts)))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49359_gate5_bench.day", level="debug")
        return "unknown"


def bench(offline_ref: float = _OFFLINE_REF_MS) -> dict:
    from nucleus.self_index.fastpath import self_query_fastpath_explain

    _rows = _jsonl(_SHADOW)
    _strict = [r for r in _rows
               if str(r.get("origin") or "") == "live"
               and str(r.get("source_path") or "") == "cortex"]
    _hist = [int(r["elapsed_ms"]) for r in _strict
             if isinstance(r.get("elapsed_ms"), (int, float))]

    _today_start = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
    _today_live = [r for r in _strict
                   if isinstance(r.get("ts"), (int, float))
                   and float(r["ts"]) >= _today_start]
    _dates: dict[str, int] = {}
    for _r in _strict:
        _dates[_day_str(_r.get("ts"))] = _dates.get(_day_str(_r.get("ts")), 0) + 1

    # 当前代码重放（去重 query，最多 26 条，与 strict live 同批）
    _queries: list[str] = []
    for _r in _strict:
        _q = str(_r.get("query") or "").strip()
        if _q and _q not in _queries:
            _queries.append(_q)
    _queries = _queries[:26]
    _replay: list[float] = []
    _empty = 0
    for _q in _queries:
        try:
            _ex = self_query_fastpath_explain(_q) or {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49359_gate5_bench.explain", level="debug")
            _ex = {}
        _ms = _ex.get("elapsed_ms")
        if isinstance(_ms, (int, float)):
            _replay.append(float(_ms))
        if not _ex.get("answer"):
            _empty += 1

    _hist_p95 = _p(_hist, 0.95)
    _rep_p95 = _p(_replay, 0.95)
    _ratio_now = (round(_rep_p95 / offline_ref, 2)
                  if _rep_p95 is not None and offline_ref else None)
    _ratio_hist = (round(_hist_p95 / offline_ref, 2)
                   if _hist_p95 is not None and offline_ref else None)
    if _ratio_now is None:
        _verdict = "no_data"
        _reason = "当前代码重放无样本"
    elif _ratio_now <= 2.0:
        _verdict = "historic_tail"
        _reason = (f"当前重放 p95={_rep_p95}ms ≈ {_ratio_now}× 离线({offline_ref}ms) ≤2× "
                   f"⇒ 8.79× 是 11-14 旧代历史尾部，不阻塞")
    else:
        _verdict = "still_slow"
        _reason = (f"当前重放 p95={_rep_p95}ms = {_ratio_now}× 离线({offline_ref}ms) >2× "
                   f"⇒ 当前仍有退化，需攒批给 fastpath 加 queue/compute/GC 分段")
    return {
        "strict_live_rows": len(_strict),
        "strict_live_dates": dict(sorted(_dates.items())),
        "historical_live_p95_ms": _hist_p95,
        "historical_ratio_vs_offline": _ratio_hist,
        "offline_ref_ms": offline_ref,
        "replay_queries": len(_queries),
        "replay_samples": len(_replay),
        "replay_empty_answers": _empty,
        "replay_now_p50_ms": _p(_replay, 0.5),
        "replay_now_p95_ms": _rep_p95,
        "ratio_now_vs_offline": _ratio_now,
        "today_live_rows": len(_today_live),
        "today_live_p95_ms": _p([int(r["elapsed_ms"]) for r in _today_live
                                 if isinstance(r.get("elapsed_ms"), (int, float))], 0.95),
        "verdict": _verdict,
        "reason": _reason,
        "note": ("不能跨进程往活体投递 query（活体长跑中、路灯不重启）；"
                 "本结果 = 当前代码重放 + shadow live 新行观测，"
                 "today_live_rows 为 shadow 实际新增（不用历史值冒充当前）"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.59 gate5 当前基准（只读 + 进程内重放）")
    _ap.add_argument("--offline-ref", type=float, default=_OFFLINE_REF_MS)
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        _r = bench(_ns.offline_ref)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49359_gate5_bench.main", level="warning")
        print(f"[m49359] benchmark 失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _pth = os.path.join(_out, "m49359_gate5_bench.json")
    with open(_pth, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49359] verdict={_r['verdict']}；报告 {_pth}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
