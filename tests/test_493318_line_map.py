# -*- coding: utf-8 -*-
"""★493.318 刀1：E711 检测三条解析路径的行号映射（七例固化回归）。"""
from __future__ import annotations

import pytest

from nucleus.self_inspector import SelfInspector

_START = 100

_CASES = [
    ("A_flat", "a = 1\nif x == None:\n    pass\n", [101]),
    ("B_nested", "if a:\n    b = 1\nc = x == None\n", [102]),
    ("C_deeper_first", "\n        b = 1\n    c = x == None\n", [102]),
    ("D_deeper_first_nested", "\n        if a:\n            b = 1\n    c = x == None\n",
     [103]),
    ("B1_leading_blank_shell", "\nx = a == None\n    y = b == None\n", [101, 102]),
    ("B2_two_leading_blanks", "\n\nx = a == None\n    y = b == None\n", [102, 103]),
    ("E_true_syntax_error", "c = (x == None\n", []),
]


@pytest.mark.parametrize("name,body,expected", _CASES, ids=[c[0] for c in _CASES])
def test_line_map(name, body, expected):
    issues = []
    SelfInspector.__new__(SelfInspector)._check_comparison_with_none(
        body, "probe.py", "probe", "m", _START, issues)
    assert [i["line"] for i in issues] == expected, name
