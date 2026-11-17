#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.55 刀4-3：灰度 S1 观测（**只读** `self_query_shadow.jsonl`）。

小林重启（pct=1）后跑：`python -X utf8 tools/m49355_s1_observe.py`
输出结构化指标：
  * 真实暴露：`answer_source ∈ {local_gray, local_full}` 行数 / 总行数；
  * **pair / request 双指标**（用 shadow 行的 session_id+query 重算理论命中率，
    request 级用行索引当 request_id —— 与 `fastpath.gray_hit_rates` 同口径）；
  * 错误率：`eval_review_*.jsonl` 里灰度行已人工回填的（partial 按 0.5 错）；
  * p95：灰度行 `elapsed_ms`。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_SHADOW = os.path.join(_ROOT, "data", "monitor", "self_query_shadow.jsonl")
_DATA_MON = os.path.join(_ROOT, "data", "monitor")
_OUT_DIR = os.path.join(_ROOT, "tmp")
_GRAY = ("local_gray", "local_full")
_REVIEW_FILE_RE = re.compile(r"^eval_review_(\d{8})\.jsonl$")
_NON_HUMAN = frozenset({"m49331_daily_review", "m49333_blind_review",
                        "blind_review", "system"})


def _jsonl(p: str) -> list[dict]:
    _out: list[dict] = []
    if not os.path.isfile(p):
        return _out
    try:
        with open(p, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49355_s1_observe.jsonl", level="debug")
                    continue
                if isinstance(_r, dict):
                    _out.append(_r)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_s1_observe.read", level="warning")
    return _out


def _p95(vals: list) -> float | None:
    if not vals:
        return None
    _v = sorted(vals)
    return float(_v[min(len(_v) - 1, int(len(_v) * 0.95))])


def observe(limit: int = 2000) -> dict:
    from nucleus.self_index.fastpath import fastpath_gray_hit
    try:
        import config as _c
        _pct = int(getattr(_c, "M49345_FASTPATH_GRAY_PERCENT", 0) or 0)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_s1_observe.pct", level="debug")
        _pct = 0

    _rows = _jsonl(_SHADOW)
    if limit and len(_rows) > limit:
        _rows = _rows[-limit:]
    _n = len(_rows)
    _gray = [r for r in _rows if str(r.get("answer_source") or "") in _GRAY]
    _expose_rate = round(len(_gray) / _n * 100, 2) if _n else None

    _pair_hits = 0
    _req_hits = 0
    for _i, _r in enumerate(_rows):
        _sid, _q = _r.get("session_id"), _r.get("query")
        if fastpath_gray_hit(_sid, _q, _pct):
            _pair_hits += 1
        if fastpath_gray_hit(_sid, _q, _pct, request_id=f"r{_i}"):
            _req_hits += 1
    _pair_rate = round(_pair_hits / _n * 100, 2) if _n else None
    _req_rate = round(_req_hits / _n * 100, 2) if _n else None

    # 错误率：有效复核文件里的灰度行
    _rev: list[dict] = []
    for _p in glob.glob(os.path.join(_DATA_MON, "eval_review_*.jsonl")):
        if not _REVIEW_FILE_RE.match(os.path.basename(_p)):
            continue
        for _r in _jsonl(_p):
            if _r.get("void"):
                continue
            if str(_r.get("reviewed_by") or "").strip() in _NON_HUMAN:
                continue
            if str(_r.get("answer_source") or "") not in _GRAY:
                continue
            if str(_r.get("human_label") or "").strip() not in ("true", "false", "partial"):
                continue
            _rev.append(_r)
    _false = sum(1 for r in _rev if str(r.get("human_label")).strip() == "false")
    _partial = sum(1 for r in _rev if str(r.get("human_label")).strip() == "partial")
    _err = round((_false + 0.5 * _partial) / len(_rev), 4) if _rev else None

    _lat = [int(r["elapsed_ms"]) for r in _gray
            if isinstance(r.get("elapsed_ms"), (int, float))]
    _shadow_lat = [int(r["elapsed_ms"]) for r in _rows
                   if str(r.get("answer_source") or "") not in _GRAY
                   and isinstance(r.get("elapsed_ms"), (int, float))
                   and r.get("would_answer") is not None]

    # ★493.56 刀3-2（烛微 E10）：当日样本数 + 达标判据（1% 下太稀，一眼看出够不够）
    import time as _t
    _today_start = _t.mktime(_t.strptime(_t.strftime("%Y-%m-%d"), "%Y-%m-%d"))
    _today_rows = sum(1 for r in _rows
                      if isinstance(r.get("ts"), (int, float))
                      and float(r["ts"]) >= _today_start)
    _gate_n = 30

    _issues: list[str] = []
    if _pct > 0 and _expose_rate is not None and _expose_rate > max(2.0, _pct * 2):
        _issues.append(f"暴露率 {_expose_rate}% 超 2×pct({_pct}%)")
    if _err is not None and _err > 0.05:
        _issues.append(f"gray 错误率 {_err:.1%} >5%")
    _ok = not _issues and _pct > 0 and (len(_gray) > 0)
    return {
        "gray_percent": _pct, "shadow_rows": _n, "gray_rows": len(_gray),
        "expose_rate_pct": _expose_rate,
        "pair_hit_rate_pct": _pair_rate, "request_hit_rate_pct": _req_rate,
        "gray_review_rows": len(_rev), "gray_error_rate": _err,
        "gray_latency_p95_ms": _p95(_lat),
        "shadow_latency_p95_ms": _p95(_shadow_lat),
        "today_rows": _today_rows,
        "today_gate_threshold": _gate_n,
        "today_gate": ("够（≥30）" if _today_rows >= _gate_n
                       else f"不够（{_today_rows}/{_gate_n}，还差 {_gate_n - _today_rows} 条）"),
        "status": "ok" if _ok else ("no_traffic" if _pct <= 0 or not _gray else "issue"),
        "issues": _issues,
        "note": ("pair 级为理论暴露（同 session 同 query 稳定）；request 级按每次请求重算，"
                 "更接近真实暴露率；样本不够时用 tools/m49356_replay_eval.py 出离线基线"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.55 灰度 S1 观测（只读）")
    _ap.add_argument("--limit", type=int, default=2000, help="只看最近 N 行")
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        _r = observe(_ns.limit)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49355_s1_observe.main", level="warning")
        print(f"[m49355] 观测失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49355_s1_observe.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49355] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
