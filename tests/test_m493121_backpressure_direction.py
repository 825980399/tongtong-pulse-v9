# -*- coding: utf-8 -*-
"""★493.121 刀1（M-1）：背压放行方向修正 —— 12 例（任务书 §2.7）。

语义基础：`config.PULSE_PRIORITY` **数值越大越优先**（BACKGROUND=1 … LIGHT_SPEED=10）。
三档：>=7 无条件放行 / <=3 按 1/N 抽样配给 / 中间 NORMAL(5) 维持拒绝。

全部走**真实入口** `_admit_layer_task`（不直接调判据表达式）。
fixture 比 `test_m483._mk_field` 多补 `_m488_lock` / `_event_dropped`
—— 那是**拒绝路径**记账要用的字段（真实 `InfoField.__init__` 一定有，裸夹具漏了）。
"""
from __future__ import annotations

import os
import sys
import threading
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.field.InfoField import InfoField


class _Q:
    def __init__(self, depth):
        self.depth = depth

    def qsize(self):
        return self.depth


class _Pool:
    def __init__(self, depth):
        self._work_queue = _Q(depth)


def _mk_field(cap=5000, bp_on=True, slot=10, allow_min=7, bg_max=3):
    f = InfoField.__new__(InfoField)          # 裸对象：跳过 __init__（与既有夹具同法）
    f._layer_queue_limits = {"L0": cap, "L1": 500, "L2": 300, "L3": 300}
    f._layer_rejected_count = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    f._layer_overflow_allowed = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    f._layer_lifeline_admitted = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    f._layer_last_reject_ts = {"L0": None, "L1": None, "L2": None, "L3": None}
    f._overflow_priority_allow = 3            # 回退路径用
    f._lock = threading.Lock()
    f._layer_pools = {}
    f._organ_concurrent_lock = None
    f.pulse_core = None
    # ★493.121 刀1 字段
    f._m493121_bp_on = bool(bp_on)
    f._m493121_allow_min = int(allow_min)
    f._m493121_bg_max = int(bg_max)
    f._m493121_bg_slot = int(slot)
    f._m493121_bg_probe = 0
    f._m493121_high_admitted = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    f._m493121_bg_admitted = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
    # ★拒绝路径记账字段（真实 __init__ 都有；裸夹具补齐，否则 _m488_record_drop 炸）
    f._m488_lock = threading.Lock()
    f._event_dropped = {}
    # ★快照路径字段（`get_backpressure_stats` → `get_per_organ_attribution` 要读）
    f._m49364_per_organ = {}
    return f


def _admit(f, depth, priority=5, event_type="system.status.request", layer="L0"):
    return f._admit_layer_task(layer, _Pool(depth), "organ_x", priority, event_type)


class TestM493121Direction(unittest.TestCase):
    """§2.7 的 1~12 例。"""

    def test_01_light_speed_admitted(self):
        f = _mk_field()
        self.assertTrue(_admit(f, 5000, 10))
        self.assertEqual(f._m493121_high_admitted["L0"], 1)
        self.assertEqual(f._layer_rejected_count["L0"], 0)

    def test_02_critical_admitted(self):
        f = _mk_field()
        self.assertTrue(_admit(f, 5000, 9))
        self.assertEqual(f._m493121_high_admitted["L0"], 1)

    def test_03_high_admitted(self):
        f = _mk_field()
        self.assertTrue(_admit(f, 5000, 7))
        self.assertEqual(f._m493121_high_admitted["L0"], 1)

    def test_04_normal_rejected(self):
        f = _mk_field()
        self.assertFalse(_admit(f, 5000, 5))
        self.assertEqual(f._layer_rejected_count["L0"], 1)
        self.assertEqual(f._m493121_high_admitted["L0"], 0)

    def test_05_background_one_in_ten(self):
        f = _mk_field()
        _seq = [_admit(f, 5000, 1) for _ in range(10)]
        self.assertEqual(sum(_seq), 1, "低优必须恰好 1/10 放行")
        self.assertEqual(f._m493121_bg_admitted["L0"], 1)
        self.assertEqual(f._layer_rejected_count["L0"], 9)

    def test_06_low_one_in_ten(self):
        f = _mk_field()
        _seq = [_admit(f, 5000, 3) for _ in range(10)]
        self.assertEqual(sum(_seq), 1)

    def test_07_slot_zero_rejects_all(self):
        f = _mk_field(slot=0)
        _seq = [_admit(f, 5000, 1) for _ in range(10)]
        self.assertEqual(sum(_seq), 0, "slot=0 ⇒ 低优不给配给")
        self.assertEqual(f._m493121_bg_admitted["L0"], 0)

    def test_08_rollback_reproduces_old_behaviour(self):
        """`_m493121_bp_on=False` ⇒ 逐字旧判据：HIGH(7) 拒、BACKGROUND(1) 放。"""
        f = _mk_field(bp_on=False)
        self.assertFalse(_admit(f, 5000, 7))
        self.assertTrue(_admit(f, 5000, 1))
        self.assertEqual(f._m493121_high_admitted["L0"], 0)

    def test_09_hard_cap_still_wins(self):
        """硬顶（L0 5000×4=20000）在放行之前 ⇒ priority=10 也拒。"""
        f = _mk_field()
        self.assertFalse(_admit(f, 20000, 10))
        self.assertEqual(f._m493121_high_admitted["L0"], 0)

    def test_10_lifeline_before_priority(self):
        """白名单命中 ⇒ 计 lifeline_admitted，且**不**计入 overflow_high_admitted。"""
        f = _mk_field()
        self.assertTrue(_admit(f, 5000, 10, event_type="system.alarm"))
        self.assertEqual(f._layer_lifeline_admitted["L0"], 1)
        self.assertEqual(f._m493121_high_admitted["L0"], 0)
        self.assertEqual(f._layer_overflow_allowed["L0"], 0)

    def test_11_under_limit_no_counters(self):
        f = _mk_field()
        self.assertTrue(_admit(f, 4999, 5))
        self.assertEqual(f._m493121_high_admitted["L0"], 0)
        self.assertEqual(f._m493121_bg_admitted["L0"], 0)
        self.assertEqual(f._layer_overflow_allowed["L0"], 0)

    def test_12_stats_has_two_new_keys(self):
        f = _mk_field()
        _admit(f, 5000, 7)                  # 高优放行 1 次
        _st = f.get_backpressure_stats()
        self.assertIn("L0", _st)
        self.assertIsInstance(_st["L0"]["overflow_high_admitted"], int)
        self.assertIsInstance(_st["L0"]["overflow_bg_admitted"], int)
        self.assertEqual(_st["L0"]["overflow_high_admitted"], 1)


class TestM493121bLogText(unittest.TestCase):
    """★493.121b 刀5：放行日志文案按**实际路数**分（旧版低优抽样也打「高优门槛>=7」）。"""

    def _capture(self, bp_on, pri, times=1):
        import nucleus.field.InfoField as _M
        _calls = []

        class _FakeLog:
            def warning(self, msg, *a, **k):
                _calls.append(str(msg))

        _orig = _M._module_logger
        _M._module_logger = _FakeLog()
        try:
            _f = _mk_field(bp_on=bp_on)
            for _ in range(times):
                _admit(_f, 5000, pri)
        finally:
            _M._module_logger = _orig
        return "\n".join(_calls)

    def test_13_high_log_says_high(self):
        _s = self._capture(True, 10)
        self.assertIn("高优放行>=7", _s)
        self.assertNotIn("低优配给", _s)

    def test_14_bg_log_says_bg_and_no_high(self):
        _s = self._capture(True, 1, times=10)
        self.assertIn("低优配给1/10", _s)
        self.assertNotIn("高优", _s, "低优配给的日志里不得出现「高优」二字")

    def test_15_rollback_log_says_rollback(self):
        _s = self._capture(False, 1)
        self.assertIn("灰度回退", _s)
        self.assertNotIn("高优放行", _s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
