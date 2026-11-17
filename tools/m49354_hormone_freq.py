#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.54 刀7：情绪写入频率测量（只测量，不实现 WAL 扩展）。

目的：给「emotion_state 若上 WAL，应每次 commit 还是按分钟聚合」提供数据依据。

做法：
  1. **静态**：AST 解析 `PulseHormones.py`，列出 `_current_emotion/_emotion_intensity`
     的全部赋值点及其归属函数（区分「初始化/恢复」与「事件驱动变化」）；
  2. **动态**：统计 `logs/pulse.log` 里情绪相关行（`情绪|hormones.detect|情感`）的
     按天/按小时分布，估计事件驱动写入频率；
  3. 输出频率估计 + 聚合策略建议 → `tmp/m49354_hormone_freq.json`。

只读：不改任何生产数据。
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_TARGETS = ("self._current_emotion", "self._emotion_intensity")
_LOG = os.path.join(_ROOT, "logs", "pulse.log")
_HORMONES = os.path.join(_ROOT, "organs", "endocrine", "PulseHormones.py")


def _static_assignments() -> list[dict]:
    try:
        _src = open(_HORMONES, encoding="utf-8").read()
        _tree = ast.parse(_src)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49354_hormone_freq.static", level="warning")
        return []
    _out = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for _sub in ast.walk(_n):
            if not isinstance(_sub, ast.Assign):
                continue
            for _tg in _sub.targets:
                _a = ast.unparse(_tg)
                if _a in _TARGETS:
                    _out.append({
                        "line": _sub.lineno,
                        "func": _n.name,
                        "target": _a,
                        "value": ast.unparse(_sub.value)[:60],
                        "kind": ("init" if _n.name == "__init__"
                                 else ("restore" if _n.name.startswith("set_")
                                       else "event_driven")),
                    })
    return sorted(_out, key=lambda x: x["line"])


def _log_frequency() -> dict:
    if not os.path.isfile(_LOG):
        return {"exists": False}
    _pat = re.compile(r"情绪|hormones\.detect|HormonesEvent|情感")
    _by_hour = collections.Counter()
    _by_day = collections.Counter()
    _n = 0
    try:
        with open(_LOG, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                if not _pat.search(_l):
                    continue
                _n += 1
                _m = re.match(r"(\d{4}-\d\d-\d\d) (\d\d)", _l)
                if _m:
                    _by_day[_m.group(1)] += 1
                    _by_hour[_m.group(2)] += 1
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49354_hormone_freq.log", level="warning")
    return {"exists": True, "emotion_lines": _n,
            "by_day": dict(sorted(_by_day.items())),
            "by_hour": dict(sorted(_by_hour.items()))}


def measure() -> dict:
    _st = _static_assignments()
    _dyn = _log_frequency()
    _event = [x for x in _st if x["kind"] == "event_driven"]
    _days = len(_dyn.get("by_day") or {}) or 1
    _per_day = round((_dyn.get("emotion_lines") or 0) / _days, 1)
    _per_min = round(_per_day / (24 * 60), 4)

    # 聚合建议的判据（阈值来自「WAL 每天多写多少行」的运维成本）
    if _per_min >= 1.0:
        _rec = "按分钟聚合"
        _why = (f"事件驱动写入 ≈{_per_min:.2f} 次/分钟（≥1）→ 每次 commit 会让 WAL 每天"
                f"多出 >1440 行，建议按分钟聚合（同分钟取最后一次 + 最大强度）")
    elif _per_day >= 50:
        _rec = "按分钟聚合"
        _why = (f"事件驱动写入 ≈{_per_day} 次/天（≥50）→ 情绪强度是连续衰减值，"
                f"中间态无恢复价值，建议按分钟聚合")
    else:
        _rec = "每次 commit 可接受（仍建议按分钟聚合）"
        _why = (f"事件驱动写入 ≈{_per_day} 次/天（<50）→ 每次 commit 的 WAL 增量很小；"
                f"但情绪强度为连续衰减值，按分钟聚合仍更省且不丢恢复价值")
    return {
        "source": {"static": os.path.relpath(_HORMONES, _ROOT),
                   "dynamic": os.path.relpath(_LOG, _ROOT)},
        "assignments": _st,
        "event_driven_assignments": len(_event),
        "dynamic": _dyn,
        "estimated_events_per_day": _per_day,
        "estimated_events_per_minute": _per_min,
        "recommendation": _rec,
        "reason": _why,
        "note": ("只测量，不实现 WAL 扩展；emotion_state 接入 StateCommitter 时再按本建议"
                 "决定 commit 粒度（493.53 刀6 的 manifest v2 已预留 states 多键）"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.54 刀7 情绪写入频率测量")
    _ap.add_argument("--out-dir", default="", help="报告输出目录（缺省 tmp/）")
    _ns = _ap.parse_args()
    try:
        _r = measure()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49354_hormone_freq.main", level="warning")
        print(f"[m49354] 测量失败：{_e}")
        return 2
    _out = _ns.out_dir or os.path.join(_ROOT, "tmp")
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49354_hormone_freq.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps({k: _r[k] for k in ("event_driven_assignments",
                                        "estimated_events_per_day",
                                        "estimated_events_per_minute",
                                        "recommendation")},
                     ensure_ascii=False, indent=2))
    print(f"\n[m49354] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
