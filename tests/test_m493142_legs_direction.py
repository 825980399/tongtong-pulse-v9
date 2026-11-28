# -*- coding: utf-8 -*-
"""★493.142 反向用例（6 条）—— 双腿自主方向三条拍板落地。

1. 刀1 熔断 + node_pool 非空 ⇒ 走 _strategy_explore + INFO「熔断降级走本地节点池」
2. 刀1 熔断 + node_pool 为空 ⇒ WARNING「熔断降级无本地可及题」+ 返回 None
3. 刀2 方向与近 32 条过近 ⇒ 预检命中 + growth_memory 收 reroute 信号
4. 刀2 方向全新 ⇒ 预检不命中
5. 刀3 prompt 口径含「新增领域」，源码不再含「目标是增加到」（注释除外）
6. 合体：_m49_skipped_dup / _m49_skipped_irrelevant 语义未被破坏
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

import nucleus.cognitive.growth_memory as _gm_mod
from organs.motor.PulseLegs import PulseLegs


def _mk_legs(explore_ret=True, node_pool="OBJ"):
    _inst = object.__new__(PulseLegs)
    _inst._cooldown_until = time.time() + 60
    _inst.node_pool = object() if node_pool == "OBJ" else node_pool
    _inst._logs = []
    _inst._log = lambda lvl, msg: _inst._logs.append((str(lvl), msg))
    _inst._extract_search_query = lambda q: q
    _inst._strategy_explore = lambda d: explore_ret
    return _inst


class TestM493142LegsDirection(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_cooldown_degrades_to_explore(self):
        _inst = _mk_legs(explore_ret=True)
        with mock.patch("nucleus.SearchIntentClassifier.get_intent_classifier",
                        side_effect=ImportError("skip")):
            _r = _inst._search_web("测试")
        self.assertIsNone(_r)
        _msgs = " ".join(m for _l, m in _inst._logs)
        self.assertIn("熔断降级走本地节点池", _msgs)
        self.assertTrue(any(l == "INFO" for l, m in _inst._logs if "熔断降级" in m))

    def test_02_cooldown_no_pool_warns(self):
        _inst = _mk_legs(explore_ret=False, node_pool=None)
        with mock.patch("nucleus.SearchIntentClassifier.get_intent_classifier",
                        side_effect=ImportError("skip")):
            _r = _inst._search_web("测试")
        self.assertIsNone(_r)
        _warn = [m for l, m in _inst._logs if l == "WARNING" and "熔断降级无本地可及题" in m]
        self.assertTrue(_warn, f"缺 WARNING: {_inst._logs}")

    # ---------- 刀2 ----------
    def test_03_precheck_hit_and_reroute(self):
        from collections import deque
        _inst = object.__new__(PulseLegs)
        _inst._m49_recent_topics = deque(["量子计算基础概论"], maxlen=32)
        _inst._m49_topic_dedup_on = lambda: True
        _inst._m49_dedup_cfg = lambda: (32, 0.8)
        _inst._logs = []
        _inst._log = lambda lvl, msg: _inst._logs.append((str(lvl), msg))
        _hit = _inst._m493142_precheck_similar("量子计算基础概论")
        self.assertIsNotNone(_hit, "过近主题应命中")

        with mock.patch.object(_gm_mod, "note_dedup_skip",
                               return_value={"reroute": True, "streak": 3}) as _m_skip:
            _inst._m49_topic_filter_on = lambda: False
            _inst._m49_dedup_hit = lambda d: "量子计算基础概论"
            _inst._m49_skipped_dup = 0
            _inst._m493118_audit = lambda *a, **k: None
            _inst._add_learn_task("量子计算基础概论")
        self.assertTrue(_m_skip.called, "应上报换源信号（预检或去重任一路径）")

    def test_04_precheck_miss_for_new_topic(self):
        from collections import deque
        _inst = object.__new__(PulseLegs)
        _inst._m49_recent_topics = deque(["量子计算基础概论"], maxlen=32)
        _inst._m49_topic_dedup_on = lambda: True
        _inst._m49_dedup_cfg = lambda: (32, 0.8)
        self.assertIsNone(_inst._m493142_precheck_similar("明代家具榫卯结构"))

    # ---------- 刀3 ----------
    def test_05_prompt_metric_changed(self):
        _p = os.path.join(_ROOT, "organs", "brain", "PulseInnerWorld.py")
        with open(_p, encoding="utf-8") as _f:
            _lines = _f.readlines()
        _code = [ln for ln in _lines if not ln.lstrip().startswith("#")]
        _joined = "".join(_code)
        self.assertNotIn("目标是增加到", _joined, "代码里仍有旧口径")
        self.assertIn("新增领域数", _joined)
        self.assertIn("新主题占比提升", _joined)

    # ---------- 合体 ----------
    def test_06_counters_semantics_intact(self):
        _inst = object.__new__(PulseLegs)
        _inst._m49_skipped_dup = 0
        _inst._m49_skipped_irrelevant = 0
        _inst._logs = []
        _inst._log = lambda lvl, msg: _inst._logs.append((str(lvl), msg))
        _inst._m49_topic_filter_on = lambda: True
        _inst._m49_is_relevant_topic = lambda d: False
        _inst._m493118_audit = lambda *a, **k: None
        _inst._m49_recent_topics = __import__("collections").deque(maxlen=32)
        _inst._m49_dedup_cfg = lambda: (32, 0.8)
        _inst._add_learn_task("对话碎片")
        self.assertEqual(_inst._m49_skipped_irrelevant, 1,
                         "无关主题计数语义被破坏")
        _inst._m49_is_relevant_topic = lambda d: True
        _inst._m493142_precheck_similar = lambda d: None
        _inst._m49_dedup_hit = lambda d: "x"
        _inst._add_learn_task("重复主题")
        self.assertEqual(_inst._m49_skipped_dup, 1,
                         "重复主题计数语义被破坏")


if __name__ == "__main__":
    unittest.main(verbosity=2)
