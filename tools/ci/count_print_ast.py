# -*- coding: utf-8 -*-
"""493.340 刀7：print 口径唯一基线（AST，排除 __main__ 块）。"""
import argparse
import ast
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TARGETS = ("nucleus", "organs", "functions", "utils", "main.py")


class _Visitor(ast.NodeVisitor):
    def __init__(self):
        self.depth_main = 0
        self.hits = 0

    def visit_If(self, node):
        _is_main = (isinstance(node.test, ast.Compare)
                    and isinstance(node.test.left, ast.Name)
                    and node.test.left.id == "__name__")
        if _is_main:
            self.depth_main += 1
            for _n in node.body:
                self.visit(_n)
            self.depth_main -= 1
            for _n in node.orelse:
                self.visit(_n)
            return
        self.generic_visit(node)

    def visit_Call(self, node):
        if (self.depth_main == 0 and isinstance(node.func, ast.Name)
                and node.func.id == "print"):
            self.hits += 1
        self.generic_visit(node)


def scan(root=None, targets=None):
    _root = os.path.abspath(root) if root else ROOT
    _targets = tuple(targets) if targets is not None else TARGETS
    per_file = {}
    total = 0
    for t in _targets:
        p = os.path.join(_root, t)
        files = [p] if os.path.isfile(p) else [
            os.path.join(d, f) for d, _s, fs in os.walk(p) for f in fs
            if f.endswith(".py") and "__pycache__" not in d]
        for f in files:
            try:
                v = _Visitor()
                v.visit(ast.parse(open(f, encoding="utf-8", errors="ignore").read()))
            except SyntaxError as _e:
                __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
                    _e, "count_print_ast.parse", level="debug")
                continue
            if v.hits:
                rel = os.path.relpath(f, _root).replace("\\", "/")
                per_file[rel] = v.hits
                total += v.hits
    return {"total": total, "per_file": dict(sorted(per_file.items())),
            "per_file_count": len(per_file),
            "generated_at": datetime.date.today().isoformat(),
            "rule": "ast.Call func.id=='print'，排除 if __name__=='__main__' 块"}


DEFAULT_BASELINE = os.path.join(ROOT, "tools", "ci", "baselines", "print_baseline_20261214.json")


def check_baseline(root=None, baseline_path=None) -> int:
    """★493.370 刀3(A51)：只比增量，只读基线不自动改写。"""
    _bp = baseline_path or DEFAULT_BASELINE
    with open(_bp, encoding="utf-8") as _f:
        _base = json.load(_f)
    _b_total = int(_base.get("total", 0) or 0)
    _b_pf = _base.get("per_file") or {}
    _cur = scan(root=root)
    _c_total = int(_cur.get("total", 0) or 0)
    _c_pf = _cur.get("per_file") or {}
    _lines = []
    if _c_total > _b_total:
        _lines.append(f"total: 当前 {_c_total} > 基线 {_b_total}")
    for _f in sorted(set(_c_pf) | set(_b_pf)):
        _c = int(_c_pf.get(_f, 0) or 0)
        _b = int(_b_pf.get(_f, 0) or 0)
        if _c > _b:
            _lines.append(f"{_f}: 当前 {_c} > 基线 {_b}")
    if _lines:
        for _x in _lines[:20]:
            print(_x)
        return 1
    print(f"OK total={_c_total} baseline={_b_total}")
    return 0


if __name__ == "__main__":
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--json", action="store_true")
    _ap.add_argument("--check", action="store_true")
    _ap.add_argument("--baseline", default=DEFAULT_BASELINE)
    _ap.add_argument("--root", default=ROOT)
    _a = _ap.parse_args()
    if _a.check:
        sys.exit(check_baseline(root=_a.root, baseline_path=_a.baseline))
    _r = scan(root=_a.root if _a.root else None)
    print(json.dumps(_r, ensure_ascii=False, indent=2) if _a.json else _r["total"])
