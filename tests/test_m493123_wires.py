# -*- coding: utf-8 -*-
"""★493.123 刀2/刀3/刀5 单测（刀4 见 test_m493123_m9_subsystem_snapshot.py）。

- 刀2（M-4 前置计数）：3 例
- 刀3（M-6 死锁采样闸）：3 例
- 刀5（静默刀1 开闸）：1 例
"""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
import nucleus.m491_deadlock as _DL
from organs.brain import PulseInnerWorld as _PIW

# ====================== 刀2：M-4 前置计数 ======================

class TestM493123M4FrontCounter(unittest.TestCase):
    def setUp(self):
        with _PIW._M4_LOCK:
            _PIW._M4_COUNTS.clear()

    def tearDown(self):
        with _PIW._M4_LOCK:
            _PIW._M4_COUNTS.clear()

    def test_01_counts_total_and_busy(self):
        """真实入口 1 次（no_endpoint）+ 2 次 channel_busy ⇒ total=3 / giveup=3。"""
        _obj = _PIW.PulseInnerWorld.__new__(_PIW.PulseInnerWorld)
        _obj._log = lambda *a, **k: None
        # 真实入口：patch 端点解析返回 None ⇒ 走 no_endpoint 出口
        with mock.patch.object(_PIW.PulseInnerWorld, "_m31_branch_endpoint",
                               return_value=None):
            self.assertIsNone(
                _obj._generate_branch_with_model("问", "分支A", "prompt"))
        # 另两次「入口 + channel_busy」：channel_busy 需 stub 渠道池，此处只验计数口径
        # （`total` 只在**入口**自增，故要显式配对，否则 giveup_rate 会 >1）
        _PIW._m4_count("total")
        _PIW._m4_count("channel_busy")
        _PIW._m4_count("total")
        _PIW._m4_count("channel_busy")
        _st = _PIW.m4_front_stats()
        self.assertEqual(_st["total"], 3)
        self.assertEqual(_st["giveup"], 3)
        self.assertEqual(_st["by_reason"].get("no_endpoint"), 1)
        self.assertEqual(_st["by_reason"].get("channel_busy"), 2)
        self.assertEqual(_st["giveup_rate"], 1.0)

    def test_02_all_exits_wired_statically(self):
        """函数区间内 `_m4_count` 调用 ≥ 8（1 total + 7 出口）。"""
        with open(os.path.join(_ROOT, "organs", "brain", "PulseInnerWorld.py"),
                  encoding="utf-8") as _f:
            _src = _f.read()
        _i = _src.index("def _generate_branch_with_model")
        _j = _src.index("def _is_valid_branch_content", _i)
        _body = _src[_i:_j]
        self.assertGreaterEqual(_body.count("_m4_count("), 8, "7 出口 + 1 total")

    def test_03_switch_off_zero_counts(self):
        with mock.patch.object(config, "ENABLE_M493123_M4_FRONT_COUNTER", False,
                               create=True):
            _obj = _PIW.PulseInnerWorld.__new__(_PIW.PulseInnerWorld)
            _obj._log = lambda *a, **k: None
            with mock.patch.object(_PIW.PulseInnerWorld, "_m31_branch_endpoint",
                                   return_value=None):
                _obj._generate_branch_with_model("问", "分支A", "p")
        _st = _PIW.m4_front_stats()
        self.assertEqual(_st["total"], 0)
        self.assertEqual(_st["giveup"], 0)
        self.assertEqual(_st["by_reason"], {})


# ====================== 刀3：M-6 采样闸 ======================

class TestM493123M6SampleGate(unittest.TestCase):
    def setUp(self):
        with _DL._LOCK:
            _DL._WAITS.clear()
            _DL._OWNERS.clear()
        self._p = [
            mock.patch.object(config, "ENABLE_M491_DEADLOCK_DETECT", True,
                              create=True),
            mock.patch.object(_DL, "_ring_seen", return_value=False),
        ]
        for _x in self._p:
            _x.start()

    def tearDown(self):
        for _x in reversed(self._p):
            _x.stop()
        with _DL._LOCK:
            _DL._WAITS.clear()
            _DL._OWNERS.clear()

    def test_01_rate_zero_never_detects(self):
        """rate=0 ⇒ 50 次 `note_wait_start` 全 sampled=False、`_find_ring` 0 次。"""
        _calls = {"n": 0}
        _orig = _DL._find_ring

        def _spy(_edges):
            _calls["n"] += 1
            return _orig(_edges)

        _tid = threading.get_ident()
        with mock.patch.object(config, "M491_DEADLOCK_SAMPLE_RATE", 0.0,
                               create=True), \
                mock.patch.object(_DL, "_find_ring", side_effect=_spy):
            for _ in range(50):
                _out = _DL.note_wait_start("organA", owner_tid=_tid + 999)
                self.assertIs(_out["sampled"], False)
                self.assertIsNone(_out["ring"])
        self.assertEqual(_calls["n"], 0, "采样闸必须挡在 _find_ring 之前")

    def test_02_rate_one_detects_ring(self):
        """rate=1.0 + 人工 A→B→A ⇒ ring 非空且 dump 存在。"""
        _tid = threading.get_ident()
        _other = _tid + 12345
        with _DL._LOCK:
            # 人为造「other 在等我」：other → me
            _DL._WAITS[_other] = ("organB", _tid, time.time())
        with mock.patch.object(config, "M491_DEADLOCK_SAMPLE_RATE", 1.0,
                               create=True), \
                mock.patch.object(_DL, "dump_ring",
                                  return_value={"ring": "dumped"}) as _mk:
            _out = _DL.note_wait_start("organA", owner_tid=_other)
        self.assertIs(_out["sampled"], True)
        self.assertIsNotNone(_out["ring"], _out)
        self.assertIn("dump", _out)
        self.assertEqual(_mk.call_count, 1)

    def test_03_long_wait_backfill(self):
        """rate=0 + `note_wait_end(wait_ms=1500)`，剩余图埋环 ⇒ `ring2` 非空。"""
        _tid = threading.get_ident()
        _a, _b = _tid + 111, _tid + 222
        with _DL._LOCK:
            _DL._WAITS[_a] = ("organX", _b, time.time())
            _DL._WAITS[_b] = ("organY", _a, time.time())
        with mock.patch.object(config, "M491_DEADLOCK_SAMPLE_RATE", 0.0,
                               create=True), \
                mock.patch.object(config, "M491_LONG_WAIT_MS", 1000.0,
                                  create=True):
            _out = _DL.note_wait_end("organZ", 1500.0)
        self.assertIsNotNone(_out["ring2"], _out)


# ====================== 刀5：静默刀1 开闸 ======================

class TestM493123SilentSwitch(unittest.TestCase):
    def test_01_switch_true_and_sites_present(self):
        self.assertIs(config.ENABLE_M49390_SOFT_REPORT_WIRING, True)
        for _rel in ("nucleus/_silent_except.py",
                     "nucleus/llm/channel_health.py",
                     "nucleus/reasoning/ReasoningWorkerPool.py"):
            with open(os.path.join(_ROOT, _rel), encoding="utf-8") as _f:
                _s = _f.read()
            self.assertIn("ENABLE_M49390_SOFT_REPORT_WIRING", _s, _rel)


if __name__ == "__main__":
    unittest.main(verbosity=2)
