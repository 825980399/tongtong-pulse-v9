# -*- coding: utf-8 -*-
"""★493.126 刀1/刀2：内稳态评估器（纯函数）— 5 例。

首版 `ENABLE_M493126_HOMEOSTASIS=False` ⇒ **只算 deviations，不产生 action**。
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.homeostasis import evaluate

_KEYS14 = ("ENABLE_M493126_HOMEOSTASIS", "M493126_SAMPLE_SEC",
           "M493126_DEVIATION_K", "M493126_RECOVER_K",
           "M493126_ACTION_COOLDOWN_SEC", "M493126_MAX_ACTIONS_PER_HOUR",
           "M493126_RSS_LOW_MB", "M493126_RSS_HIGH_MB",
           "M493126_CPU_HIGH_PCT", "M493126_QUEUE_RATIO",
           "M493126_P95_MS", "M493126_LOCK_P95_MS",
           "M493126_LOCK_MAX_MS", "M493126_CHANNEL_SUCCESS_MIN")


class TestM493126Homeostasis(unittest.TestCase):
    def test_01_fourteen_keys_and_default_off(self):
        for _k in _KEYS14:
            self.assertTrue(hasattr(config, _k), _k)
        self.assertIs(config.ENABLE_M493126_HOMEOSTASIS, False)
        self.assertEqual(config.M493126_RSS_HIGH_MB, 7500.0)

    def test_02_empty_sample_does_not_raise(self):
        _r = evaluate({}, config)
        self.assertEqual(_r["deviations"], [])
        self.assertTrue(_r["steady"])
        self.assertIs(_r["enabled"], False)

    def test_03_normal_values_are_steady(self):
        _r = evaluate({
            "ts": 1.0, "rss_mb": 6500.0, "cpu_pct": 30.0,
            "queue": {"L0": 100, "caps": {"L0": 5000}},
            "lock": {}, "p95_ms": 100.0,
            "channel": {"total": 10, "ok": 10},
        }, config)
        self.assertTrue(_r["steady"], _r["deviations"])
        self.assertEqual(_r["deviations"], [])

    def test_04_rss_over_soft_cap_level1_no_action(self):
        """7700 超 7500 软上界 2.7%（<10%）⇒ level=1，且不产生任何 action。"""
        _r = evaluate({"rss_mb": 7700.0}, config)
        self.assertEqual(len(_r["deviations"]), 1)
        self.assertEqual(_r["deviations"][0]["kind"], "memory")
        self.assertEqual(_r["deviations"][0]["level"], 1)
        self.assertEqual(_r["actions"], [])
        self.assertEqual(_r["levels"]["memory"], 1)

    def test_05_pure_module_no_io_or_thread(self):
        """纯函数硬约束：文件里不得出现 threading / sleep / open(。"""
        _p = os.path.join(_ROOT, "nucleus", "homeostasis.py")
        with open(_p, encoding="utf-8") as _f:
            _s = _f.read()
        for _bad in ("threading", "sleep", "open("):
            self.assertNotIn(_bad, _s, _bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
