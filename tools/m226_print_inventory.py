# -*- coding: utf-8 -*-
"""★493.226F：organs/ + nucleus/ 的 print 清单（只读，不改代码）。

用法：python tools/m226_print_inventory.py
产出：data/reports/m226_print_inventory.json
"""
from __future__ import annotations

import ast
import json
import os
import sys

sys.path.insert(0, r"d://xinrenlei//tongtong-pulse-v9")
from nucleus._silent_except import silent_exc  # noqa: E402

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
OUT = os.path.join(ROOT, "data", "reports", "m226_print_inventory.json")


def _func_name(tree, lineno):
    _best = "<module>"
    for _n in ast.walk(tree):
        if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _n.lineno <= lineno <= getattr(_n, "end_lineno", _n.lineno):
                if _best == "<module>" or _n.lineno >= 0:
                    _best = _n.name
    return _best


def _in_main_guard(tree, lineno):
    for _n in tree.body:
        if isinstance(_n, ast.If) and isinstance(_n.test, ast.Compare):
            _t = _n.test
            if (isinstance(_t.left, ast.Name) and _t.left.id == "__name__"
                    and _n.lineno <= lineno <= getattr(_n, "end_lineno", _n.lineno)):
                return True
    return False


def main() -> int:
    items = []
    for _base in ("organs", "nucleus"):
        for _dp, _dn, _fn in os.walk(os.path.join(ROOT, _base)):
            for _f in _fn:
                if not _f.endswith(".py"):
                    continue
                _p = os.path.join(_dp, _f)
                try:
                    _src = open(_p, encoding="utf-8", errors="ignore").read()
                    _tree = ast.parse(_src)
                except Exception as _e:
                    silent_exc(_e, where="m226_print_inventory.parse", level="debug")
                    continue
                for _n in ast.walk(_tree):
                    if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Name) \
                            and _n.func.id == "print":
                        items.append({
                            "file": os.path.relpath(_p, ROOT).replace(os.sep, "/"),
                            "line": _n.lineno,
                            "func": _func_name(_tree, _n.lineno),
                            "class": "in_main" if _in_main_guard(_tree, _n.lineno) else "runtime",
                        })
    _in_main = sum(1 for x in items if x["class"] == "in_main")
    _runtime = len(items) - _in_main
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"total": len(items), "in_main": _in_main, "runtime": _runtime,
                   "items": items}, f, ensure_ascii=False, indent=1)
    print(f"[493.226F] print 总数={len(items)} in_main={_in_main} runtime={_runtime}")
    print(f"report: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
