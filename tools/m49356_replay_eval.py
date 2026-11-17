#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.56 刀3-1：离线 replay 质量基线（**只读 eval**，不写 `data/`）。

背景（烛微 E10）：灰度 pct=1 时线上 shadow 每天只有个位数样本，`gray>=10` 门槛
一周都凑不满。本工具用**既有 eval 样本**离线跑 fastpath，产出「质量基线」：
  * 五分类分布（substantive / none / code_path / code_path_expected / out_of_scope / graceful）
  * substantive_rate、error_like_rate（none+code_path 占比）
  * 耗时 p95
  * **明确标注「这是离线基线，不是线上暴露」**——灰度命中率仍只能看线上 shadow。

数据源优先级：
  1. ``data/monitor/eval_samples_49322.jsonl``（150 条原始 eval）
  2. ``data/monitor/eval_samples_49344_answered.jsonl``（重采后）

用法：
    python -X utf8 tools/m49356_replay_eval.py
    python -X utf8 tools/m49356_replay_eval.py --source <path> --limit 150
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_SOURCES = [
    os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl"),
    os.path.join(_ROOT, "data", "monitor", "eval_samples_49344_answered.jsonl"),
]
_OUT_DIR = os.path.join(_ROOT, "tmp")


def _load(path: str, limit: int) -> list[dict]:
    _rows: list[dict] = []
    if not os.path.isfile(path):
        return _rows
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49356_replay_eval.load", level="debug")
                    continue
                if isinstance(_r, dict) and str(_r.get("query") or "").strip():
                    _rows.append(_r)
                if limit and len(_rows) >= limit:
                    break
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49356_replay_eval.read", level="warning")
    return _rows


def _p95(vals: list) -> float | None:
    if not vals:
        return None
    _v = sorted(vals)
    return float(_v[min(len(_v) - 1, int(len(_v) * 0.95))])


def replay(source: str | None = None, limit: int = 150) -> dict:
    from nucleus.self_index.fastpath import self_query_fastpath_explain
    from tools.m49345_fourway import classify

    _src = source or next((p for p in _SOURCES if os.path.isfile(p)), "")
    if not _src or not os.path.isfile(_src):
        return {"error": "no_source", "tried": [os.path.relpath(p, _ROOT)
                                                for p in (_SOURCES + [source] if source else _SOURCES)]}
    _rows = _load(_src, limit)
    _classes: dict[str, int] = {}
    _lat: list[float] = []
    for _r in _rows:
        _q = str(_r.get("query") or "")
        try:
            _ex = self_query_fastpath_explain(_q) or {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49356_replay_eval.explain", level="debug")
            _ex = {}
        _ans = str(_ex.get("answer") or "")
        _cls = classify(_ans, _r.get("category"))
        _classes[_cls] = _classes.get(_cls, 0) + 1
        if isinstance(_ex.get("elapsed_ms"), (int, float)):
            _lat.append(float(_ex["elapsed_ms"]))
    _n = len(_rows) or 1
    _sub = _classes.get("substantive", 0)
    _err_like = _classes.get("none", 0) + _classes.get("code_path", 0)
    return {
        "source": os.path.relpath(_src, _ROOT),
        "rows": len(_rows),
        "classes": dict(sorted(_classes.items(), key=lambda kv: -kv[1])),
        "substantive_rate_pct": round(_sub / _n * 100, 2),
        "error_like_rate_pct": round(_err_like / _n * 100, 2),
        "latency_p95_ms": _p95(_lat),
        "latency_samples": len(_lat),
        "note": ("离线质量基线（用 eval 样本重放 fastpath），**不是线上暴露率**；"
                 "灰度命中率仍以 self_query_shadow.jsonl 的 local_gray 行为准"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.56 离线 replay 质量基线（只读）")
    _ap.add_argument("--source", default="", help="eval jsonl 路径（缺省自动选）")
    _ap.add_argument("--limit", type=int, default=150)
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        _r = replay(_ns.source or None, _ns.limit)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49356_replay_eval.main", level="warning")
        print(f"[m49356] replay 失败：{_e}")
        return 2
    if _r.get("error"):
        print(json.dumps(_r, ensure_ascii=False, indent=2))
        return 1
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49356_replay_eval.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49356] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
