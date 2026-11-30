# -*- coding: utf-8 -*-
"""★493.158 反向用例：comparison_with_none 检测器（5 例）。

关键负例：
  · `f() == None` 不报（Call 可能重载 __eq__）
  · `None == x` 不报（反向，修复药方正则只匹配正向 ⇒ 报了也修不了）
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_inspector import SelfInspector


def _mk():
    """最小实例化：只挂检测器实际用到的 `_generate_fix_suggestion`。"""
    _i = object.__new__(SelfInspector)
    _i._generate_fix_suggestion = lambda t, f, m, ln: f"[{t}] {f}:{m}:{ln}"
    return _i


def _run(body: str) -> list[dict]:
    _issues: list[dict] = []
    _mk()._check_comparison_with_none(body, "x.py", "org", "m", 100, _issues)
    return _issues


class TestM493158ComparisonWithNone(unittest.TestCase):
    def test_01_eq_none_reports(self):
        _r = _run("def m():\n    if x == None:\n        return 1\n")
        self.assertEqual(len(_r), 1, f"应报 1 条: {_r}")
        self.assertEqual(_r[0]["type"], "comparison_with_none")
        self.assertEqual(_r[0]["line"], 101, "行号应按 start_line 偏移")
        self.assertIn("is None", _r[0]["suggestion"] + _r[0]["description"])

    def test_02_neq_none_reports(self):
        _r = _run("def m():\n    if x != None:\n        return 1\n")
        self.assertEqual(len(_r), 1, f"应报 1 条: {_r}")
        self.assertEqual(_r[0]["type"], "comparison_with_none")

    def test_03_attribute_reports(self):
        _r = _run("def m():\n    if obj.attr == None:\n        return 1\n")
        self.assertEqual(len(_r), 1, f"应报 1 条: {_r}")

    def test_04_call_on_left_not_reported(self):
        """`f() == None` 不报 —— Call 可能重载 __eq__（numpy/pandas 等）。"""
        self.assertEqual(_run("def m():\n    if f() == None:\n        return 1\n"), [])

    def test_05_reversed_not_reported(self):
        """`None == x` 不报 —— 修复药方正则只匹配正向，报了也修不了。"""
        self.assertEqual(_run("def m():\n    if None == x:\n        return 1\n"), [])

    def test_06_severity_and_registration(self):
        """severity 表有条目 + 主循环注册在位（静态断言）。"""
        import inspect
        import re
        from nucleus import self_inspector as _si
        _src = inspect.getsource(_si)
        self.assertIn('"comparison_with_none": "medium"', _src)
        self.assertRegex(_src, r"self\._check_comparison_with_none\(body, file_path")


if __name__ == "__main__":
    unittest.main(verbosity=2)
