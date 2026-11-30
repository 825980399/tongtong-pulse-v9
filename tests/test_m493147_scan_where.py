# -*- coding: utf-8 -*-
"""★493.147 反向用例：扫描器 has_where 口径（6 种形态）+ 集成断言。

前 5 种合法写法必须判 has_where=True，第 6 种真缺必须判 False。
集成：重跑扫描器，`缺 where` 应为 7（只剩 tools/stdp_experiment）。
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS_XR = os.path.join(_ROOT, "tools", "xingrui")
for _p in (_ROOT, _TOOLS_XR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import silent_fail_scan as sfs  # noqa: E402


def _body(src: str):
    """把一段 try/except 源码解析出 handler 的 body。"""
    _node = ast.parse(src).body[0]
    assert isinstance(_node, ast.Try), "样例必须是 try/except"
    return _node.handlers[0].body


class TestM493147ScanWhere(unittest.TestCase):
    def _has(self, src: str) -> bool:
        _h, _line = sfs.where_given(_body(src))
        self.assertIsNotNone(_line, f"应能定位到 call 行: {src[:60]}")
        return _h

    def test_01_positional_constant(self):
        self.assertTrue(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, "main.py:29", level="debug")\n'))

    def test_02_positional_fstring(self):
        self.assertTrue(self._has(
            'try:\n    x()\nexcept Exception as _te:\n'
            '    silent_exc(_te, f"DailyScheduler._run_tick_hooks:{name}", level="debug")\n'))

    def test_03_keyword_fstring(self):
        self.assertTrue(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, where=f"restart_organ.ids:{name}")\n'))

    def test_04_keyword_concat(self):
        self.assertTrue(self._has(
            'try:\n    x()\nexcept Exception as _e:\n'
            '    silent_exc(_e, where="seed_evidence::load_rows " + name)\n'))

    def test_05_keyword_constant(self):
        self.assertTrue(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, where="lif_shadow::flush")\n'))

    def test_06_really_missing(self):
        self.assertFalse(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, level="debug")\n'))

    def test_07_empty_string_is_missing(self):
        """空串/None 不算"有值"。"""
        self.assertFalse(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, "", level="debug")\n'))
        self.assertFalse(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, None, level="debug")\n'))

    def test_08_plain_variable_is_conservative_false(self):
        """纯变量做 where（无法静态确定）⇒ 保守 False（不放过可能的真缺）。"""
        self.assertFalse(self._has(
            'try:\n    x()\nexcept Exception as e:\n'
            '    silent_exc(e, _where_var)\n'))

    def test_09_line_points_at_call(self):
        _h, _line = sfs.where_given(_body(
            'try:\n    x()\nexcept Exception as e:\n'
            '\n\n    silent_exc(e, level="debug")\n'))
        self.assertEqual(_line, 6, f"应记 call 行(6)，实际 {_line}")

    def test_10_integration_missing_count_is_7(self):
        """集成：重跑扫描器，缺 where 应为 7（只剩 tools/stdp_experiment）。"""
        _script = os.path.join(_TOOLS_XR, "silent_fail_scan.py")
        _r = subprocess.run([sys.executable, _script], cwd=_ROOT,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=180)
        _out = (_r.stdout or "") + (_r.stderr or "")
        _m = re.search(r"缺 where：(\d+)", _out)
        self.assertIsNotNone(_m, f"未解析到缺 where 计数: {_out[-300:]}")
        self.assertEqual(int(_m.group(1)), 7, f"缺 where 应为 7，实际 {_m.group(1)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
