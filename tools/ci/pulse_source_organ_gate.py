# -*- coding: utf-8 -*-
"""493.344 刀0：publish/emit 缺 source_organ 的提交前守卫（AST，只读）。"""
import argparse
import ast
import json
import os

SKIP_DIRS = {".git", "__pycache__", "tmp", "tools", "tests", "docs"}
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _dict_has_source(node):
    if not isinstance(node, ast.Dict):
        return False
    return any(isinstance(k, ast.Constant) and k.value == "source_organ" for k in node.keys)


class _V(ast.NodeVisitor):
    def __init__(self, rel):
        self.rel = rel
        self.hits = []

    def visit_Call(self, node):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if name == "publish" and node.args and isinstance(node.args[0], ast.Dict):
            if not _dict_has_source(node.args[0]):
                self.hits.append({"file": self.rel, "line": node.lineno,
                                  "call": "publish", "keys": [getattr(k, "value", "?")
                                                              for k in node.args[0].keys]})
        elif name == "emit" and node.args and isinstance(node.args[-1], ast.Dict):
            if not any(kw.arg == "source_organ" for kw in node.keywords) and not _dict_has_source(node.args[-1]):
                self.hits.append({"file": self.rel, "line": node.lineno,
                                  "call": "emit", "keys": []})
        self.generic_visit(node)


def scan(root):
    hits = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if not f.endswith(".py"):
                continue
            p = os.path.join(base, f)
            rel = os.path.relpath(p, root).replace("\\", "/")
            try:
                tree = ast.parse(open(p, encoding="utf-8", errors="ignore").read())
            except SyntaxError as _e:
                __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
                    _e, "pulse_source_organ_gate.parse", level="debug")
                continue
            v = _V(rel)
            v.visit(tree)
            hits.extend(v.hits)
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--baseline", default=os.path.join(ROOT, "tools", "ci", "baselines",
                                                       "pulse_source_organ_baseline.json"))
    ap.add_argument("--fail-on-hit", action="store_true")
    a = ap.parse_args()
    try:
        _b = json.load(open(a.baseline, encoding="utf-8"))
    except (OSError, ValueError) as _e:
        __import__("nucleus._silent_except", fromlist=["silent_exc"]).silent_exc(
            _e, "pulse_source_organ_gate.baseline_read", level="debug")
        _b = {}
    _wl = {(x.get("file"), int(x.get("line", 0))) for x in (_b.get("whitelist") or [])}
    hits = scan(a.root)
    new = [h for h in hits if (h["file"], h["line"]) not in _wl]
    for h in hits:
        tag = "已知" if (h["file"], h["line"]) in _wl else "新增"
        print(f"  [{tag}] {h['file']}:{h['line']} call={h['call']} keys={h['keys']}")
    print(f"[OK] 扫描完成：命中={len(hits)} 白名单={len(hits)-len(new)} 新增={len(new)}")
    if new:
        print(f"[FAIL] 未登记缺 source_organ 调用 {len(new)} 处（补 source_organ 或登记白名单）")
        return 2 if a.fail_on_hit else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
