#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.87 刀7（活账 #13.5）：RSS「空转」只读报表（**不改任何开关/不做任何释放**）。

## 背景

`nucleus/mnemosyne/release_policy.py` 有 G2/G3/G4 释放策略与阈值，但
`config.ENABLE_MEMORY_RELEASE_TREE=False`（默认关闭）⇒ 内存台阶上去了不会自动回落。
问题：**「RSS 不回落」到底是被开关关掉了，还是本来就该这么高？** 此前无法回答。

## 本工具做什么（只读）

读 `health_snapshot.json` + `release_policy.thresholds()`，输出：

| 列 | 含义 |
|---|---|
| `rss_mb` / `heap_mb` | 当前读数 |
| `level` | 按 g2/g3/g4 阈值判「落在哪一档」 |
| `release_enabled` | 释放树开关是否开（**只读，不改**） |
| `idle_explainable` | RSS 高能否被「开关关 + 档位」解释 |
| `advice` | 建议（**只是文字，不执行**） |

**红线**：本工具不调用任何释放动作、不改 config、不重启、不 eval。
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

_SNAP = os.path.join(_ROOT, "data", "monitor", "health_snapshot.json")
_OUT = os.path.join(_ROOT, "data", "monitor", "rss_idle_report_49387.json")


def _read_json(_p: str):
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49387_rss_idle_report.read", level="warning")
        return None


def _thresholds() -> dict:
    try:
        from nucleus.mnemosyne.release_policy import thresholds
        return thresholds()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49387_rss_idle_report.thresholds", level="warning")
        return {}


def _release_enabled() -> bool:
    try:
        import config
        return bool(getattr(config, "ENABLE_MEMORY_RELEASE_TREE", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49387_rss_idle_report.flag", level="debug")
        return False


def _level(_heap: float | None, _t: dict) -> str:
    if _heap is None:
        return "unknown"
    if _heap >= float(_t.get("g4_heap_mb", 2000.0)):
        return "G4"
    if _heap >= float(_t.get("g3_heap_mb", 1700.0)):
        return "G3"
    if _heap >= float(_t.get("g2_heap_mb", 1200.0)):
        return "G2"
    return "below_g2"


def build() -> dict:
    _snap = _read_json(_SNAP) or {}
    _mem = _snap.get("memory") or {}
    _rss = _mem.get("process_rss_mb")
    # heap 口径：优先 heap_mb / heap_used_mb，缺失则用 rss 近似（标注）
    _heap = _mem.get("heap_mb") or _mem.get("heap_used_mb") or _rss
    _t = _thresholds()
    _on = _release_enabled()
    _lvl = _level(float(_heap) if isinstance(_heap, (int, float)) else None, _t)
    _steady = _mem.get("steady_growth_mb_per_min")
    _explain = None
    _advice = []
    if _lvl in ("G2", "G3", "G4"):
        if not _on:
            _explain = True
            _advice.append(
                f"RSS 落在 {_lvl} 档但释放树关闭（ENABLE_MEMORY_RELEASE_TREE=False）"
                f"⇒ **不回落是预期行为**，不是泄漏。开闸需单独决策（本刀不做）。")
        else:
            _explain = False
            _advice.append(f"释放树已开但仍在 {_lvl} 档 ⇒ 需查是否被 cooldown/idle 卡住。")
    else:
        _explain = True
        _advice.append("RSS 低于 G2 阈值 ⇒ 无需释放。")
    if isinstance(_steady, (int, float)) and _steady > 0:
        _advice.append(f"steady_growth={_steady:.1f} MB/min > 0 ⇒ 仍有增长，"
                       f"建议看 memory_step_trace.jsonl 的阶跃归因。")
    return {
        "batch": "493.87",
        "ts": round(time.time(), 3),
        "mode": "只读（不释放、不改 config、不重启）",
        "rss_mb": _rss, "heap_mb": _heap,
        "steady_growth_mb_per_min": _steady,
        "thresholds": _t,
        "release_enabled": _on,
        "level": _lvl,
        "idle_explainable": _explain,
        "advice": _advice,
        "note": ("heap 口径缺失时用 rss 近似（health_snapshot 无 heap 字段）；"
                 "「可解释=开关关+档位」不代表没问题，只是「不是 bug」。"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--print", action="store_true")
    _ns = _ap.parse_args()
    _r = build()
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    if _ns.print or True:
        print(json.dumps({k: _r[k] for k in
                          ("rss_mb", "heap_mb", "level", "release_enabled",
                           "idle_explainable")}, ensure_ascii=False))
        for _a in _r["advice"]:
            print("  ·", _a)
    print(f"[m49387] -> {os.path.relpath(_OUT, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
