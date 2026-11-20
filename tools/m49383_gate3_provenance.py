#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.83 刀7：gate3 盲评 provenance 治理（活账 #1 ①）。

## 问题

切主笔门禁 8/8 是脚本 PASS，但 gate3 的 90 条盲评存在 provenance 缺口：
  * `reviewed_by` 全 = "星轨"（**一人标**）；
  * **无 `reviewed_at` 时间戳**（无法判断什么时候标的）；
  * **无第二评审人交叉记录**（复评不可重放）。

`_gate3` 只查「reviewed_by 不是实现者」，不查「独立评审人 ≥2 / 可重放」
⇒ 一人标也放行。

## 本工具做两件事（**不伪造复评**）

1. **补 `reviewed_at`**：从已有 `ts` / `review_date` / 文件 mtime 推真实时间
   （`reviewed_at_source` 记录推导依据，便于审计）；
2. **复评对照表**：为每条输出 `{query, human_label, machine_labeled_correct,
   reviewed_by, reviewed_at, re_reviewed_by, re_reviewed_at, verdict}`，
   `re_reviewed_by` **留空并标 `pending`**——本工具**不产生第二评审人**。

## 用法

    python -X utf8 tools/m49383_gate3_provenance.py            # 补字段 + 出对照表
    python -X utf8 tools/m49383_gate3_provenance.py --dry-run  # 只看统计
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_REVIEW_RE = re.compile(r"^eval_review_(\d{8})\.jsonl$")
_RECHECK = os.path.join(_ROOT, "data", "monitor",
                        "eval_review_recheck_20261121.jsonl")


def _reviewed_at(_r: dict, _file_mtime: float) -> tuple[float | None, str]:
    """取「评定时刻」：优先已有 reviewed_at，其次 ts，再次 review_date，最后文件 mtime。"""
    _v = _r.get("reviewed_at")
    if isinstance(_v, (int, float)) and _v > 0:
        return float(_v), "existing"
    _v = _r.get("ts")
    if isinstance(_v, (int, float)) and _v > 0:
        return float(_v), "ts"
    _d = str(_r.get("review_date") or "").strip()
    if _d:
        for _fmt in ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d"):
            try:
                return time.mktime(time.strptime(_d, _fmt)), "review_date"
            except ValueError as _e_f:  # noqa: BLE001
                silent_exc(_e_f, where="m49383_gate3_provenance.review_date_fmt",
                           level="debug")
                continue
    if _file_mtime > 0:
        return _file_mtime, "file_mtime"
    return None, "missing"


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()
    _files = [p for p in glob.glob(os.path.join(_ROOT, "data", "monitor",
                                               "eval_review_*.jsonl"))
              if _REVIEW_RE.match(os.path.basename(p))]
    if not _files:
        print("[刀7] 未找到 eval_review_YYYYMMDD.jsonl")
        return 2

    _stat = {"files": 0, "rows": 0, "no_at": 0, "filled": 0,
             "re_reviewed": 0, "pending": 0}
    _recheck_rows = []
    for _p in _files:
        _stat["files"] += 1
        _mtime = os.path.getmtime(_p)
        _rows = []
        try:
            with open(_p, encoding="utf-8", errors="replace") as _f:
                for _l in _f:
                    _l = _l.strip()
                    if not _l:
                        continue
                    try:
                        _rows.append(json.loads(_l))
                    except json.JSONDecodeError as _e:
                        silent_exc(_e, where="m49383_gate3_provenance.parse",
                                   level="debug")
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49383_gate3_provenance.read", level="debug")
            continue
        _changed = 0
        for _r in _rows:
            if not isinstance(_r, dict):
                continue
            _stat["rows"] += 1
            _at, _src = _reviewed_at(_r, _mtime)
            if _r.get("reviewed_at") is None:
                _stat["no_at"] += 1
                if _at is not None:
                    _r["reviewed_at"] = round(_at, 3)
                    _r["reviewed_at_source"] = _src
                    _changed += 1
                    _stat["filled"] += 1
            # 复评字段：**本工具不制造第二评审人**，只补空占位
            _r.setdefault("re_reviewed_by", "")
            _r.setdefault("re_reviewed_at", None)
            if str(_r.get("re_reviewed_by") or "").strip():
                _stat["re_reviewed"] += 1
                _verdict = "re_reviewed"
            else:
                _stat["pending"] += 1
                _verdict = "pending_single_reviewer"
            _recheck_rows.append({
                "query": _r.get("query"),
                "human_label": _r.get("human_label"),
                "machine_labeled_correct": _r.get("machine_labeled_correct"),
                "reviewed_by": _r.get("reviewed_by"),
                "reviewed_at": _r.get("reviewed_at"),
                "re_reviewed_by": _r.get("re_reviewed_by") or None,
                "re_reviewed_at": _r.get("re_reviewed_at"),
                "verdict": _verdict,
            })
        if _changed and not _ns.dry_run:
            _tmp = _p + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                for _r in _rows:
                    _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
            os.replace(_tmp, _p)
        print(f"[刀7] {os.path.basename(_p)}: rows={len(_rows)} "
              f"补 reviewed_at={_changed}")

    if not _ns.dry_run:
        os.makedirs(os.path.dirname(_RECHECK), exist_ok=True)
        with open(_RECHECK, "w", encoding="utf-8") as _f:
            for _r in _recheck_rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")

    print("\n[刀7] STATS", json.dumps(_stat, ensure_ascii=False))
    print(f"[刀7] 复评对照表：{os.path.relpath(_RECHECK, _ROOT)}"
          f"（{len(_recheck_rows)} 行，全部 pending 单评审——**未伪造复评**）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
