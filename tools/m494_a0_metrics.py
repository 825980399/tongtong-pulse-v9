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


def _pair_ts(row: dict) -> tuple[float | None, float | None]:
    """★493.83 刀3：取 `(submitted_at, verdict_at)` 成对时间戳。

    这是 A0「转速（submitted→verdict 端到端耗时）」的唯一数据源。
    兼容几种等价命名（不同闭环阶段写入的字段名不一致）。
    """
    _sub = None
    _ver = None
    for _k in ("submitted_at", "submitted_ts", "generated_at", "created_at"):
        _v = row.get(_k)
        if isinstance(_v, (int, float)) and _v > 0:
            _sub = float(_v)
            break
    for _k in ("verdict_at", "verdict_ts", "gate_at", "applied_at", "saved_at"):
        _v = row.get(_k)
        if isinstance(_v, (int, float)) and _v > 0:
            _ver = float(_v)
            break
    return _sub, _ver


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

    # ★493.83 刀3：转速 = 「submitted → verdict」端到端耗时（单位：小时）。
    #   关键：必须**区分「数据源缺」与「真无样本」**——
    #     ① 所有条目都取不到成对时间戳 ⇒ `data_source_status="missing_fields"`
    #        （是闭环没写字段，工具要能说清，而不是记个 None 了事）；
    #     ② 字段在、但 7 天内 0 条成对样本 ⇒ `"no_samples"`（真的有样本时为 attached）。
    _pairs: list[float] = []
    _pair_missing = 0
    for _r in _rows:
        if not isinstance(_r, dict):
            continue
        _sub, _ver = _pair_ts(_r)
        if _sub is None or _ver is None or _ver < _sub:
            _pair_missing += 1
            continue
        if _ver >= _cut:
            _pairs.append(_ver - _sub)

    _speed = None
    if _pairs:
        _speed = round(sum(_pairs) / len(_pairs) / 3600.0, 4)
        _ds_status = "attached"
        _speed_note = (f"可算：{len(_pairs)} 条成对样本的 submitted→verdict "
                       f"平均 {_speed} 小时")
    elif _rows:
        _ds_status = "missing_fields"
        _speed_note = (f"数据源缺：{len(_rows)} 条补丁里 {_pair_missing} 条取不到"
                       f"成对 submitted/verdict 时间戳（闭环未落该字段）")
    else:
        _ds_status = "no_samples"
        _speed_note = "数据源已接入，当前补丁池为空（7 天无样本）"

    _caveats: list[str] = []
    if not _applied:
        _caveats.append("补丁池无 applied 条目 → 精度/吞吐不可算（不是 0）")
    if _undated:
        _caveats.append(f"{_undated} 条 applied 无时间戳，未计入 7 天窗口")
    if _ds_status == "missing_fields":
        _caveats.append("转速不可算原因=**数据源缺字段**（非「无样本」）")
    elif _ds_status == "no_samples":
        _caveats.append("数据源已接入、7 天无样本（非「未接入」）")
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
            "speed": {                           # 转速 = 闭环一圈耗时（小时）
                "value_hours": _speed,
                "sample_count": len(_pairs),
                # ★493.83 刀3：三态口径——attached（有样本）/ missing_fields（闭环没落字段）/
                #   no_samples（字段在但 7 天无样本）。**不允许再把「没接入」当「没样本」记 None。**
                "data_source_status": _ds_status,
                "definition": "submitted→verdict 端到端耗时（小时/圈），7 天内均值",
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
    print(f"  转速 speed = {_m['speed']['value_hours']} 小时/圈"
          f"（status={_m['speed'].get('data_source_status')}；"
          f"{_m['speed']['note']}）")
    print(f"\n[m494] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
