# -*- coding: utf-8 -*-
"""★493.123 刀4（M-9）：`health_snapshot` 的 `subsystems` 段 —— 3 例。

真实例化 `PulseMetricsCollector()`，调**真实入口** `_build_observability_snapshot`。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.core.PulseMetricsCollector import PulseMetricsCollector


def _mk_collector():
    return PulseMetricsCollector()


class TestM493123M9Subsystems(unittest.TestCase):
    def test_01_snapshot_has_four_subsystems(self):
        _c = _mk_collector()
        _snap = _c._build_observability_snapshot(skip_slow=True)
        self.assertIn("subsystems", _snap)
        _sub = _snap["subsystems"]
        for _k in ("observations", "write_face", "code_progress", "m4_front"):
            self.assertIn(_k, _sub, _k)
        # observations 裁剪成 {kind: int}（不是 dict）
        for _v in (_sub["observations"] or {}).values():
            self.assertIsInstance(_v, int)
        # write_face 只留四个标量，无 top / note
        if "error" not in _sub["write_face"]:
            self.assertNotIn("top", _sub["write_face"])
            self.assertNotIn("note", _sub["write_face"])

    def test_02_observations_error_isolated(self):
        """`observations.stats` 抛异常 ⇒ 该子键记 error，其余三键正常，整函数不抛。"""
        _c = _mk_collector()
        from nucleus.observability import observations as _obs
        with mock.patch.object(_obs, "stats", side_effect=RuntimeError("boom")):
            _snap = _c._build_observability_snapshot(skip_slow=True)
        _sub = _snap["subsystems"]
        self.assertIn("error", _sub["observations"])
        self.assertEqual(_sub["observations"]["error"], "RuntimeError")
        self.assertIn("write_face", _sub)
        self.assertIn("m4_front", _sub)

    def test_03_switch_off_no_key(self):
        _c = _mk_collector()
        with mock.patch.object(config, "ENABLE_M493123_SUBSYSTEM_STATS", False,
                               create=True):
            _snap = _c._build_observability_snapshot(skip_slow=True)
        self.assertNotIn("subsystems", _snap)


if __name__ == "__main__":
    unittest.main(verbosity=2)
