#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.73 刀3：把 `eval_samples_49322.jsonl` 里「类别标签当 query」改成真实问法。

背景：样本集里 3 条 query 直接是类别标签（`未知器官状态` / `模块名和器官混问` /
`模块+器官混合关系`），不是用户真实问题，会把 fourway 的分类统计带偏。

⚠️ `data/` 被 .gitignore 忽略（运行时数据），所以本脚本是**唯一入库产物**——
   换机器/干净克隆后需要跑一次才能修复样本。

用法：
    python -X utf8 tools/m49373_fix_samples.py
    python -X utf8 tools/m49373_fix_samples.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")

_FIX = {
    "未知器官状态": "查一个未知器官的状态",
    "模块名和器官混问": "InfoField 和胃是什么关系",
    "模块+器官混合关系": "模块和器官是怎么协作的",
}


def fix(path: str | None = None, dry_run: bool = False) -> dict:
    _p = path or _SAMPLES
    if not os.path.isfile(_p):
        return {"error": "no_file", "path": _p}
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    _changed = []
    for _r in _rows:
        _q = str(_r.get("query") or "").strip()
        if _q in _FIX:
            _r["query"] = _FIX[_q]
            _r["query_fixed_from"] = _q
            _changed.append({"from": _q, "to": _FIX[_q]})
    if _changed and not dry_run:
        with open(_p, "w", encoding="utf-8", newline="\n") as _f:
            for _r in _rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    return {"rows": len(_rows), "fixed": len(_changed),
            "changes": _changed, "dry_run": bool(dry_run),
            "note": "data/ 被 gitignore；本脚本是唯一入库产物"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.73 刀3 样本类别标签修复")
    _ap.add_argument("--dry-run", action="store_true")
    _ap.add_argument("--path", default="")
    _ns = _ap.parse_args()
    try:
        _r = fix(_ns.path or None, _ns.dry_run)
    except Exception as _e:  # noqa: BLE001
        sys.stderr.write(f"[m49373] 失败：{_e}\n")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
