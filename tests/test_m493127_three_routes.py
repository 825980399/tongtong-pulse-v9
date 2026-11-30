# -*- coding: utf-8 -*-
"""★493.127 刀4：三路采样补接 —— 3 例（lock / channel / p95）。

全部用**假对象**（`object.__new__` + 手挂 `info_field` / patch 渠道健康），
不实例化任何真器官、不触碰磁盘。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from organs.core.PulseMetricsCollector import PulseMetricsCollector


class _FakeInfoField:
    """最小 info_field：只提供三条真值读取口。"""

    def __init__(self):
        self._m479_lock_wait: dict = {}
        self._bp: dict = {}
        self._hs: dict = {}

    def get_backpressure_stats(self):
        return self._bp

    def get_handler_stats(self, top: int = 50):
        return self._hs


def _mk_collector() -> PulseMetricsCollector:
    _c = object.__new__(PulseMetricsCollector)
    _c.info_field = _FakeInfoField()
    return _c


class TestM493127ThreeRoutes(unittest.TestCase):
    def test_01_lock_from_m479_lock_wait(self):
        """`_m479_lock_wait={"控制器":[3,120.0,61.0]}` ⇒ 转成 count/sum_ms/max_ms。"""
        _c = _mk_collector()
        _c.info_field._m479_lock_wait = {"控制器": [3, 120.0, 61.0]}
        _out = _c._m493126_collect_sample()
        self.assertEqual(_out["lock"],
                         {"控制器": {"count": 3, "sum_ms": 120.0,
                                     "max_ms": 61.0}})

    def test_02_channel_summed_per_channel(self):
        """逐渠道汇总：`calls=0` 的不计入；`ok = round(rate*calls)`。"""
        _c = _mk_collector()
        _snap = {"a": {"calls": 10, "success_rate": 0.9},
                 "b": {"calls": 0, "success_rate": 1.0}}
        _fake = mock.MagicMock()
        _fake.snapshot.return_value = _snap
        with mock.patch("nucleus.llm.channel_health.get_channel_health",
                        return_value=_fake):
            _out = _c._m493126_collect_sample()
        self.assertEqual(_out["channel"]["total"], 10)
        self.assertEqual(_out["channel"]["ok"], 9)

    def test_03_p95_takes_max_and_none_when_empty(self):
        """`p95_ms` 取全池最慢；空表 ⇒ None。"""
        _c = _mk_collector()
        _c.info_field._hs = {
            "organA:evt1": {"p95_ms": 1.5, "count": 10},
            "organB:evt2": {"p95_ms": 3.2, "count": 5},
        }
        self.assertEqual(_c._m493126_collect_sample()["p95_ms"], 3.2)

        _c.info_field._hs = {}
        self.assertIsNone(_c._m493126_collect_sample()["p95_ms"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
