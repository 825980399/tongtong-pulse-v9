#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.64 刀4-B：把样本生成器误当 query 的「类别标签」重造成真实问法。

背景（gate3 盲评 #19/#58）：`eval_review_20261118.jsonl` 里有两行 query 是
**类别标签**（「模块名和器官混问」「未知器官状态」），不是用户真实问法——
评审判 partial 是因为「query 本身不成立」，不是 fastpath 答错。

做法：按 query 精确匹配替换成真实问法，并用**当前代码**重算 `actual_answer`
（保留 `answer_source`/`ts`/`proc_gen`，不写 `auto_label`/`human_label`）。

用法：
    python -X utf8 tools/m49364_sample_fix.py
    python -X utf8 tools/m49364_sample_fix.py --dry-run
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

_REVIEW = os.path.join(_ROOT, "data", "monitor", "eval_review_20261118.jsonl")

# 类别标签 → 真实问法（只这两条；其余保持不变）
_FIX = {
    "模块名和器官混问": "InfoField 和胃是什么关系",
    "未知器官状态": "查一个未知器官的状态",
}


def fix(review: str | None = None, dry_run: bool = False) -> dict:
    from nucleus.self_index.fastpath import self_query_fastpath_explain

    _p = review or _REVIEW
    if not os.path.isfile(_p):
        return {"error": "no_file", "path": _p}
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    _changed = []
    for _r in _rows:
        _q = str(_r.get("query") or "").strip()
        if _q not in _FIX:
            continue
        _new_q = _FIX[_q]
        _old = _q
        _r["query"] = _new_q
        _r["query_fixed_from"] = _old
        _t0 = time.perf_counter()
        try:
            _ex = self_query_fastpath_explain(_new_q) or {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49364_sample_fix.explain", level="debug")
            _ex = {}
        _ms = _ex.get("elapsed_ms")
        if not isinstance(_ms, (int, float)):
            _ms = round((time.perf_counter() - _t0) * 1000, 2)
        _ans = _ex.get("answer") or f"（fastpath 未给出答案；query={_new_q}）"
        _r["actual_answer"] = {"answer": _ans,
                               "action_id": _ex.get("action_id"),
                               "elapsed_ms": round(float(_ms), 2)}
        _r["human_label"] = ""          # 重造样本后原标签失效，留空待复评
        _r["reviewed_by"] = ""
        _changed.append({"from": _old, "to": _new_q,
                         "action_id": _ex.get("action_id")})
    if not dry_run and _changed:
        _tmp = _p + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            for _r in _rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
        os.replace(_tmp, _p)
    return {"path": os.path.relpath(_p, _ROOT), "rows": len(_rows),
            "fixed": len(_changed), "changes": _changed, "dry_run": bool(dry_run),
            "note": "类别标签重造为真实问法；human_label 已清空待人工复评"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.64 刀4-B 类别标签样本重造")
    _ap.add_argument("--review", default="")
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()
    try:
        _r = fix(_ns.review or None, _ns.dry_run)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49364_sample_fix.main", level="warning")
        print(f"[m49364] 失败：{_e}")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
