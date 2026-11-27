# -*- coding: utf-8 -*-
"""★493.137：刀2（并发安全）+ 刀3（动机单轮耗时）两条断言。

说明：任务书 §4.3 说「写进现有 493.135 单测文件」，但 493.135 **没有单测文件**
（当批只跑了临时脚本）⇒ 新建本文件，并在交付报告里登记该偏差。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.genesis.HebbianLearner import HebbianLearner
from organs.core.PulseMotivationCycle import PulseMotivationCycle


class TestM493137(unittest.TestCase):
    # ---------- 刀2：并发写 200 次不抛 RuntimeError ----------
    def test_01_node_connections_concurrent_write_safe(self):
        _h = HebbianLearner()
        _h.enable()                      # ★真实写路径是 on_node_activated（:107），需 enabled
        _errs = []

        def _writer(_seed):
            try:
                for _i in range(200):
                    _h.on_node_activated("n%d" % ((_seed * 37 + _i) % 50))
            except Exception as _e:  # noqa: BLE001
                _errs.append(_e)

        def _reader():
            try:
                for _ in range(400):
                    _h.get_node_connections("w0")
            except Exception as _e:  # noqa: BLE001
                _errs.append(_e)

        _ts = [threading.Thread(target=_writer, args=(_s,)) for _s in range(3)]
        _ts += [threading.Thread(target=_reader) for _ in range(2)]
        for _t in _ts:
            _t.start()
        for _t in _ts:
            _t.join(timeout=30)

        _runtime = [e for e in _errs if isinstance(e, RuntimeError)
                    and "changed size" in str(e)]
        self.assertEqual(_runtime, [], f"仍有 RuntimeError: {_runtime[:2]}")
        self.assertEqual(_errs, [], f"其它异常: {_errs[:2]}")

    # ---------- 刀3：单轮耗时 < 2s ----------
    def test_02_update_motivations_under_2s(self):
        class _N:
            def __init__(self, i):
                self.node_id = "node:%06d" % i
                self.value = "v%d" % i
                self.linked_nodes = ["x"] * (i % 3)

        class _NP:
            def __init__(self, n):
                self._n = n

            def snapshot_active_nodes(self):
                return self._n

        class _Pool:
            def get_positive_experiences(self, limit=10):
                return []

            def get_negative_experiences(self, limit=5):
                return []

        _inst = object.__new__(PulseMotivationCycle)
        _inst.experience_pool = _Pool()
        _inst.node_pool = _NP([_N(i) for i in range(5000)])
        _inst._pressure_state = {"resource": 0.0, "frustration": 0.0}
        _inst._motivation_generated_count = 0
        _inst._motivations = []
        _inst._log = lambda *a, **k: None
        _inst._calculate_priority = lambda i, t: round(float(i), 2)
        _inst._add_motivation = lambda m: _inst._motivations.append(m)
        _inst._compute_trend_factor = lambda: {"trend_factor": 1.0, "report_id": None,
                                               "score_delta": None, "as_of": None}

        _t0 = time.perf_counter()
        with mock.patch.object(config, "ENABLE_M493135_CURIOSITY_SOURCE", True, create=True):
            _inst._update_motivations()
        _el = time.perf_counter() - _t0
        self.assertLess(_el, 2.0, f"单轮 {_el:.2f}s ≥ 2s（两段式没生效）")
        _c = [m for m in _inst._motivations if m.get("type") == "curiosity"]
        self.assertLessEqual(len(_c), 2, f"curiosity 超过 2 条: {len(_c)}")
        self.assertEqual({m["source"] for m in _c}, {"node_pool_gap"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
