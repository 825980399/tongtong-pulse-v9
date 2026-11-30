# -*- coding: utf-8 -*-
"""★493.139 反向用例（C3 载荷契约）：

1. 刀1：`deep_search_inline_wait` 独立为 8，`deep_search_total_timeout` 仍为 60；
2. 刀2：`verify_semantic_kernel.py` 不在定期测试的自动集里（`discover_scripts` 不返回它）。
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution.PeriodicTestScheduler import PeriodicTestScheduler


class TestM493139LongHoldPeriodic(unittest.TestCase):
    # ---------- 刀1：两个超时键互相独立 ----------
    def test_01_inline_wait_8_and_total_still_60(self):
        _cp = getattr(config, "CONTROLLER_PERMISSION", None)
        self.assertIsInstance(_cp, dict, "CONTROLLER_PERMISSION 不存在")
        self.assertEqual(_cp.get("deep_search_inline_wait"), 8,
                         "L3 等待上限必须是 8s（不是 60）")
        self.assertEqual(_cp.get("deep_search_total_timeout"), 60,
                         "深搜总预算必须仍是 60s（红线）")

    def test_02_controller_uses_inline_wait(self):
        _p = os.path.join(_ROOT, "organs", "motor", "PulseController.py")
        with open(_p, encoding="utf-8") as _f:
            _s = _f.read()
        self.assertIn('_get_config("deep_search_inline_wait", 8)', _s)
        # :3293 附近不得再用 total_timeout 作为 future.result 的超时
        _seg = _s[_s.index("_get_config(\"deep_search_inline_wait\", 8)") - 200:
                  _s.index("_get_config(\"deep_search_inline_wait\", 8)") + 60]
        self.assertNotIn("future.result(timeout=self._get_config(\"deep_search_total_timeout\"",
                         _seg)

    # ---------- 刀2：verify_semantic_kernel 不在自动集 ----------
    def test_03_semantic_kernel_not_in_auto_set(self):
        _sched = PeriodicTestScheduler(_ROOT)
        _r = _sched.discover_scripts()
        _names = set(_r.get("light") or []) | set(_r.get("heavy") or [])
        self.assertNotIn("verify_semantic_kernel.py", _names,
                         f"仍被纳入自动集: light={_r.get('light')}")
        self.assertIn("verify_phase17_1_5.py", _names, "对照组脚本丢了")

    def test_04_semantic_kernel_only_in_comments(self):
        _p = os.path.join(_ROOT, "nucleus", "evolution", "PeriodicTestScheduler.py")
        with open(_p, encoding="utf-8") as _f:
            for _ln in _f:
                if "verify_semantic_kernel" in _ln:
                    self.assertTrue(_ln.lstrip().startswith("#"),
                                    f"清单字面量残留: {_ln.strip()}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
