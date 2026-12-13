# -*- coding: utf-8 -*-
"""493.340 刀7：print 口径唯一基线（AST，排除 __main__ 块）。"""
import argparse
import ast
import datetime
import json
import os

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


def scan():
    per_file = {}
    total = 0
    for t in TARGETS:
        p = os.path.join(ROOT, t)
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
                rel = os.path.relpath(f, ROOT).replace("\\", "/")
                per_file[rel] = v.hits
                total += v.hits
    return {"total": total, "per_file": dict(sorted(per_file.items())),
            "per_file_count": len(per_file),
            "generated_at": datetime.date.today().isoformat(),
            "rule": "ast.Call func.id=='print'，排除 if __name__=='__main__' 块"}


if __name__ == "__main__":
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--json", action="store_true")
    _a = _ap.parse_args()
    _r = scan()
    print(json.dumps(_r, ensure_ascii=False, indent=2) if _a.json else _r["total"])
