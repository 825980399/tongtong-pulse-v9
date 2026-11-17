#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""494 A0 测量包：七柱三指标当前值（**只测量，不优化**；只读，写 tmp/）。

背景（烛微 5.2 / 493.58 刀7）：台账里的三指标仍是 2026-10-21 旧值
（转速 0.0764 / 精度 0.2143 / 吞吐 76），口径没钉死、无法复算。本工具把
「怎么算」写死在代码里，输出带 `criteria_version` / `code_version`，
供 494 主线每次交付对比（**禁止跨版本直接比**）。

三指标口径（钉死）：
  * **精度 precision** = `applied_within_7d / applied_total`
    （分子：7 天内被 applied 的补丁条数；分母：当前 applied 总数）；
  * **吞吐 throughput** = 近 7 天 applied 条数（**日均 = throughput / 7**，两个都给）；
  * **转速 speed** = 闭环一圈耗时（分钟）：从 `submitted` 到 `verdict` 的端到端。
    现有数据只有补丁条目、没有成对的 submitted/verdict 时间戳时，
    **明确返回 `None` + 「不可算」**，不用旧值冒充。

数据源：
  * `data/patches/pending_patches.json`（补丁池，applied 状态 + 时间）；
  * `data/monitor/health_snapshot.json`（`code_version` / `proc_gen`）。

用法：
    python -X utf8 tools/m494_a0_metrics.py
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

_PATCHES = os.path.join(_ROOT, "data", "patches", "pending_patches.json")
_SNAP = os.path.join(_ROOT, "data", "monitor", "health_snapshot.json")
_OUT_DIR = os.path.join(_ROOT, "tmp")
_CRITERIA = "494.a0.v1"          # 口径版本：改动任何指标定义必须升版本
_WINDOW_DAYS = 7


def _read_json(path: str):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m494_a0_metrics.read_json", level="debug")
        return None


def _ts_of(row: dict) -> float | None:
    """从条目里取「应用时间」：applied_at / applied_ts / created_at（按序）。"""
    for _k in ("applied_at", "applied_ts", "applied_time", "created_at", "ts"):
        _v = row.get(_k)
        if isinstance(_v, (int, float)) and _v > 0:
            return float(_v)
    return None


def measure(patches: str | None = None, snapshot: str | None = None) -> dict:
    _p = _read_json(patches or _PATCHES)
    _s = _read_json(snapshot or _SNAP) or {}
    _rows = _p if isinstance(_p, list) else ([] if _p is None else list(_p.values()))
    _applied = [r for r in _rows
                if isinstance(r, dict) and str(r.get("status") or "").lower() == "applied"]
    _now = time.time()
    _cut = _now - _WINDOW_DAYS * 86400
    _within: list[dict] = []
    _undated = 0
    for _r in _applied:
        _t = _ts_of(_r)
        if _t is None:
            _undated += 1
            continue
        if _t >= _cut:
            _within.append(_r)

    _precision = (round(len(_within) / len(_applied), 4) if _applied else None)
    _throughput = len(_within)
    _per_day = round(_throughput / _WINDOW_DAYS, 2) if _throughput else 0.0

    # 转速：需要成对的 submitted/verdict 时间戳，现有补丁池没有 → 不可算
    _speed = None
    _speed_note = ("不可算：补丁池缺少成对 submitted/verdict 时间戳"
                   f"（applied {len(_applied)} 条，其中无时间 {_undated} 条）")

    _caveats: list[str] = []
    if not _applied:
        _caveats.append("补丁池无 applied 条目 → 精度/吞吐不可算（不是 0）")
    if _undated:
        _caveats.append(f"{_undated} 条 applied 无时间戳，未计入 7 天窗口")
    _caveats.append("口径版本 494.a0.v1：跨 criteria_version 禁止直接比较")
    return {
        "criteria_version": _CRITERIA,
        "code_version": _s.get("code_version") or "unknown",
        "proc_gen": _s.get("proc_gen"),
        "measured_at": round(_now, 3),
        "data_sources": {
            "patches": os.path.relpath(patches or _PATCHES, _ROOT),
            "snapshot": os.path.relpath(snapshot or _SNAP, _ROOT),
        },
        "metrics": {
            "precision": {                       # 精度 = applied_within_7d / applied_total
                "value": _precision, "applied_total": len(_applied),
                "applied_within_7d": len(_within),
                "definition": "applied_within_7d / applied_total",
            },
            "throughput": {                      # 吞吐 = 近 7 天 applied 条数（+日均）
                "value": _throughput, "per_day": _per_day,
                "window_days": _WINDOW_DAYS,
                "definition": f"近 {_WINDOW_DAYS} 天 applied 条数；日均 = value/{_WINDOW_DAYS}",
            },
            "speed": {                           # 转速 = 闭环一圈耗时（分钟）
                "value_min": _speed,
                "definition": "submitted→verdict 端到端耗时（分钟/圈），取 7 天中位",
                "note": _speed_note,
            },
        },
        "caveats": _caveats,
        "note": "只测量不优化；台账 10-21 旧值（0.0764/0.2143/76）不参与本输出",
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="494 A0 三指标测量（只读）")
    _ap.add_argument("--patches", default="")
    _ap.add_argument("--snapshot", default="")
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        _r = measure(_ns.patches or None, _ns.snapshot or None)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m494_a0_metrics.main", level="warning")
        print(f"[m494] 测量失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m494_a0_metrics.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    _m = _r["metrics"]
    print(f"[m494] criteria={_r['criteria_version']} code={_r['code_version']}")
    print(f"  精度 precision = {_m['precision']['value']}"
          f"（{_m['precision']['applied_within_7d']}/{_m['precision']['applied_total']}）")
    print(f"  吞吐 throughput = {_m['throughput']['value']} 条/7天"
          f"（日均 {_m['throughput']['per_day']}）")
    print(f"  转速 speed = {_m['speed']['value_min']}（{_m['speed']['note']}）")
    print(f"\n[m494] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
