# -*- coding: utf-8 -*-
"""493.341：chat_service safe_print 名字/签名 import 级回归（A54）。"""
import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_chat_service_safe_print_exists_and_signature():
    import functions.chat.chat_service as cs
    assert hasattr(cs, "_m188_safe_print"), "safe_print 名字缺失（双前缀误改）"
    cs._m188_safe_print("probe", end="", flush=True)
    cs._m188_safe_print("probe2")
    cs._m188_safe_print()


def test_no_double_prefix_safe_print():
    _bad = "_m188_safe_" * 2 + "print"
    for base in ("nucleus", "organs", "functions", "utils", "tools"):
        for root, _d, files in os.walk(os.path.join(ROOT, base)):
            for f in files:
                if f.endswith(".py"):
                    s = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                    assert _bad not in s, os.path.join(root, f)


def test_safe_print_accepts_kwargs_in_ast():
    p = os.path.join(ROOT, "functions", "chat", "chat_service.py")
    with open(p, encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "_m188_safe_print")
    assert fn.args.kwarg is not None and fn.args.kwarg.arg == "kwargs"
