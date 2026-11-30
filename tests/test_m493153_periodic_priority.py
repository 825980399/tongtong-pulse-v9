# -*- coding: utf-8 -*-
"""★493.153 刀1 单测：periodic 进入 processed（排序口径统一）。

根因：`_sorted_issues` 的排序把 `local_fixable_types`（仅 13 类）当 priority=0，
而 493.141 刀4 加的 `_M493141_EXTRA_CODE_FIXABLE`（periodic_task_no_reentry）
不在其中 ⇒ priority=9（垫底）⇒ 被 `_process_count` 切片切掉 ⇒ local_eligible 恒 0。

本测验证：合并集合后 periodic 的 priority 由 9 变 0，与 13 类同档。
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.evolution import cooldown_policy as cp
from nucleus.reasoning import SafeEvolutionExecutor as E


class TestM493153PeriodicPriority(unittest.TestCase):
    def test_01_periodic_is_extra_fixable(self):
        self.assertIn("periodic_task_no_reentry", E._M493141_EXTRA_CODE_FIXABLE)
        self.assertNotIn("periodic_task_no_reentry", E._LOCAL_FIXABLE_TYPES,
                         "13 类定义不许动")

    def test_02_old_priority_was_last(self):
        """旧口径（只传 13 类）：periodic 排 9（垫底，必被切）。"""
        _p = cp.priority({"type": "periodic_task_no_reentry"},
                         local_fixable_types=set(E._LOCAL_FIXABLE_TYPES))
        self.assertEqual(_p, 9, f"旧口径应为 9，实际 {_p}")

    def test_03_new_priority_is_top(self):
        """新口径（13 类 ∪ extra）：periodic 与 13 类同档 priority=0。"""
        _merged = (set(E._LOCAL_FIXABLE_TYPES)
                   | set(E._M493141_EXTRA_CODE_FIXABLE))
        _p = cp.priority({"type": "periodic_task_no_reentry"},
                         local_fixable_types=_merged)
        self.assertEqual(_p, 0, f"新口径应为 0，实际 {_p}")
        _silent = cp.priority({"type": "silent_exception"},
                              local_fixable_types=_merged)
        self.assertEqual(_silent, 0, "13 类仍是 0")

    def test_04_business_still_last(self):
        """business_* 不得因本刀被提权（烛微 Q-3 硬边界）。"""
        _merged = (set(E._LOCAL_FIXABLE_TYPES)
                   | set(E._M493141_EXTRA_CODE_FIXABLE))
        _p = cp.priority({"type": "business_empty_aggregate"},
                         local_fixable_types=_merged)
        self.assertEqual(_p, 9, f"business 类应仍为 9，实际 {_p}")

    def test_05_sorted_slice_contains_periodic(self):
        """最小复现：候选 3 条 + 上限 2 ⇒ periodic 必须进前 2。"""
        _merged = (set(E._LOCAL_FIXABLE_TYPES)
                   | set(E._M493141_EXTRA_CODE_FIXABLE))
        _issues = [
            {"type": "business_empty_aggregate", "file": "a.py"},
            {"type": "periodic_task_no_reentry", "file": "b.py"},
            {"type": "business_duplicate_side_effect", "file": "c.py"},
        ]
        _sorted = sorted(_issues, key=lambda x: cp.priority(
            x, local_fixable_types=_merged))
        _processed = _sorted[:2]
        self.assertIn("periodic_task_no_reentry",
                      [x["type"] for x in _processed],
                      f"periodic 应进 processed，实际 {[x['type'] for x in _processed]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
