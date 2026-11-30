# -*- coding: utf-8 -*-
"""★493.143 反向用例（4 条）—— 心跳长持两源止血。

1. 刀1：info_field=None ⇒ `_maybe_run_periodic_tests` 不调 `run_cycle`，且返回很快
2. 刀1：submit 成功路径仍正常（run_cycle 由闭包在池里跑，此处只断言闭包被提交）
3. 刀2：`_heavy_tasks` 含「自主知识推导」
4. 刀2：`_derivation_in_progress` 期间重复触发 ⇒ impl 只进 1 次
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from organs.brain.PulseCodeLearner import PulseCodeLearner
from organs.brain.PulseInnerWorld import PulseInnerWorld


class TestM493143HeartbeatLongHold(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_no_sync_run_when_info_field_missing(self):
        _inst = object.__new__(PulseCodeLearner)
        _inst.info_field = None
        _inst._periodic_test_scheduler = mock.MagicMock()
        _inst._heartbeat_count = 0
        _inst._test_heartbeat_offset = 0
        _inst._test_run_interval = 1
        _inst._log = lambda *a, **k: None

        _t0 = time.perf_counter()
        _inst._maybe_run_periodic_tests()
        _el = time.perf_counter() - _t0

        self.assertEqual(_inst._periodic_test_scheduler.run_cycle.call_count, 0,
                         "info_field 未就绪时不得同步跑 run_cycle")
        self.assertLess(_el, 0.5, f"返回耗时 {_el:.2f}s，仍可能阻塞心跳")

    def test_02_submit_path_still_works(self):
        _inst = object.__new__(PulseCodeLearner)
        _if = mock.MagicMock()
        _inst.info_field = _if
        _inst._periodic_test_scheduler = mock.MagicMock()
        _inst._heartbeat_count = 0
        _inst._test_heartbeat_offset = 0
        _inst._test_run_interval = 1
        _inst._log = lambda *a, **k: None
        _inst._maybe_run_periodic_tests()
        self.assertEqual(_if.submit_adaptive_task.call_count, 1,
                         "submit 成功路径应保持（异步提交闭包）")

    # ---------- 刀2 ----------
    def test_03_heavy_tasks_contains_derivation(self):
        _p = os.path.join(_ROOT, "organs", "brain", "PulseInnerWorld.py")
        with open(_p, encoding="utf-8") as _f:
            _s = _f.read()
        self.assertIn('"自主知识推导"', _s)
        _i = _s.index("_heavy_tasks = {")
        _j = _s.index("}", _i)
        self.assertIn("自主知识推导", _s[_i:_j], "_heavy_tasks 集合未含自主知识推导")

    def test_04_reentrancy_guard_blocks_second_call(self):
        _inst = object.__new__(PulseInnerWorld)
        _inst._derivation_in_progress = False
        _inst._log = lambda *a, **k: None
        _calls = []

        def _impl():
            _calls.append(1)

        _inst._trigger_autonomous_derivation_impl = _impl
        _inst._trigger_autonomous_derivation()
        # 手动置位后再触发一次（模拟并发/未结束）
        _inst._derivation_in_progress = True
        _inst._trigger_autonomous_derivation()
        self.assertEqual(len(_calls), 1, f"防重入失效: impl 进了 {len(_calls)} 次")

    def test_05_guard_resets_after_exception(self):
        _inst = object.__new__(PulseInnerWorld)
        _inst._derivation_in_progress = False
        _inst._log = lambda *a, **k: None

        def _boom():
            raise RuntimeError("boom")

        _inst._trigger_autonomous_derivation_impl = _boom
        with self.assertRaises(RuntimeError):
            _inst._trigger_autonomous_derivation()
        self.assertFalse(_inst._derivation_in_progress,
                         "finally 未复位标志 ⇒ 后续永远不再推导")


if __name__ == "__main__":
    unittest.main(verbosity=2)
