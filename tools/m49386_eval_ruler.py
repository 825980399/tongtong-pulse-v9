#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.86 刀7（活账 #9.6）：统一 eval 尺子（criteria_version / 窗口 / 分母）。

## 问题

`nucleus/evolution/criteria_window.py` 有 `CRITERIA_VERSIONS` 与窗口常量，
`nucleus/self_index/eval_judge.py` 与 `tools/m49345_fourway.py` 各有自己的算法，
但：

1. **criteria_version 没统一**（各处默认值不同，跨版本结果被混算）；
2. **窗口没统一**（有的按 7 天、有的按文件、有的按 150 条）；
3. **分母不透明**（`substantive_rate` 的分母含哪些样本说不清）。

## 本工具做三件事

1. **锁版本**：默认取 `criteria_window.CRITERIA_VERSIONS` 的**最新版**，
   并把版本号写进输出；输入若指定别的版本 ⇒ 直接拒绝（**跨版本不混算**）。
2. **锁窗口**：固定 `CRITERIA_WINDOW_DEFAULT_SEC`（3625s）或显式 `--window-sec`。
3. **分母审计**：输出 `denominator`（总样本/有效/剔除原因计数）+ `failures[]`
   （失败样本清单，逐条 `query` + 判定）。

**可复算**：同一输入两次跑出**完全相同**的 JSON（排序确定 + 无时间戳参与分数）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_OUT = os.path.join(_ROOT, "data", "monitor", "eval_ruler_49386.json")


def _criteria_versions() -> dict:
    try:
        from nucleus.evolution.criteria_window import (
            CRITERIA_VERSIONS, CRITERIA_WINDOW_DEFAULT_SEC)
        return {"versions": dict(CRITERIA_VERSIONS),
                "default_window_sec": float(CRITERIA_WINDOW_DEFAULT_SEC)}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49386_eval_ruler.criteria", level="warning")
        return {"versions": {}, "default_window_sec": 3625.0}


def _latest_version(_vs: dict) -> str:
    """取最新 criteria 版本（按 `CRITERIA_VERSIONS` 的插入顺序，后者为更新）。"""
    return list(_vs)[-1] if _vs else "unknown"


def _input_hash(_rows: list) -> str:
    """输入指纹（排序后序列化 → 保证同内容同 hash）。"""
    _blob = json.dumps(_rows, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(_blob.encode("utf-8")).hexdigest()[:16]


def measure(_rows: list, _version: str, _window_sec: float,
            _strict_version: bool = True) -> dict:
    """★493.86 刀7：可复算的 eval 分数 + 分母审计 + 失败清单。"""
    _c = _criteria_versions()
    _vs = _c["versions"]
    if _strict_version and _vs and _version not in _vs:
        return {"error": f"criteria_version={_version} 不在 CRITERIA_VERSIONS 中"
                          f"（拒绝跨版本混算）",
                "known_versions": sorted(_vs)}

    _total = len(_rows)
    _skip: dict[str, int] = {}
    _valid: list[dict] = []
    for _r in _rows:
        if not isinstance(_r, dict):
            _skip["not_dict"] = _skip.get("not_dict", 0) + 1
            continue
        _lab = str(_r.get("human_label") or "").strip()
        if _lab not in ("true", "false", "partial"):
            _skip["no_label"] = _skip.get("no_label", 0) + 1
            continue
        _v = _r.get("criteria_version")
        if _strict_version and _v and str(_v) != _version:
            _skip["version_mismatch"] = _skip.get("version_mismatch", 0) + 1
            continue
        _valid.append(_r)

    _n = len(_valid)
    _false = sum(1 for _r in _valid if str(_r.get("human_label")).strip() == "false")
    _partial = sum(1 for _r in _valid if str(_r.get("human_label")).strip() == "partial")
    _err = round((_false + 0.5 * _partial) / _n, 6) if _n else None

    # 失败样本清单（false + partial 都算「非全对」，partial 标半错）
    _fails = [{"query": str(_r.get("query") or "")[:80],
               "human_label": str(_r.get("human_label")),
               "weight": 1.0 if str(_r.get("human_label")) == "false" else 0.5}
              for _r in _valid
              if str(_r.get("human_label")).strip() in ("false", "partial")]
    _fails.sort(key=lambda x: (x["human_label"], x["query"]))

    return {
        "criteria_version": _version,
        "window_sec": float(_window_sec),
        "input_hash": _input_hash(_rows),
        "denominator": {
            "total": _total, "valid": _n,
            "excluded": _skip,
            "excluded_total": sum(_skip.values()),
            # 分母口径写明（可审计）
            "formula": "error = (false + 0.5*partial) / valid",
        },
        "score": {
            "error": _err,
            "false": _false, "partial": _partial, "valid": _n,
        },
        "failures": _fails,
        "failure_count": len(_fails),
        "reproducible": ("同 input_hash + 同 criteria_version + 同 window_sec "
                         "⇒ 同 error（无时间戳参与计算）"),
    }


def _load_samples(_path: str) -> list:
    _rows = []
    try:
        with open(_path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _rows.append(json.loads(_l))
                except json.JSONDecodeError as _e:
                    silent_exc(_e, where="m49386_eval_ruler.parse", level="debug")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49386_eval_ruler.load", level="warning")
    return _rows


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--input", default=os.path.join(
        _ROOT, "data", "monitor", "eval_samples_49322.jsonl"))
    _ap.add_argument("--version", default="")
    _ap.add_argument("--window-sec", type=float, default=0.0)
    _ap.add_argument("--limit", type=int, default=0)
    _ns = _ap.parse_args()

    _c = _criteria_versions()
    _ver = _ns.version or _latest_version(_c["versions"])
    _win = _ns.window_sec or _c["default_window_sec"]
    _rows = _load_samples(_ns.input)
    if _ns.limit:
        _rows = _rows[:_ns.limit]
    _r = measure(_rows, _ver, _win)
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps({k: _r.get(k) for k in
                      ("criteria_version", "window_sec", "input_hash",
                       "denominator", "score", "failure_count")},
                     ensure_ascii=False, indent=2))
    print(f"[m49386] -> {os.path.relpath(_OUT, _ROOT)}")
    return 0 if not _r.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
