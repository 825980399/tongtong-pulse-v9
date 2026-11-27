# -*- coding: utf-8 -*-
"""★493.132 对话链路五缺陷收口 —— 刀1/3/4/8 测试。

刀2（预算）与刀5（注释）为静态改动，用源码断言覆盖。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np

from nucleus.llm.openai_compatible_adapter import OpenAICompatibleAdapter, _m493132_strip_think
from nucleus.semantic import VectorStore as _VS_MOD
from nucleus.semantic.VectorStore import VectorStore

_DIM = 512


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as _f:
        return _f.read()


def _mk_vs(tmpdir):
    _cfg = {"expected_dim": _DIM,
            "vector_file": os.path.join(tmpdir, "v.npz"),
            "vector_meta_file": os.path.join(tmpdir, "m.json"),
            "model_name": ""}
    with mock.patch.object(_VS_MOD, "_load_config", return_value=_cfg):
        return VectorStore()


class TestM493132Dialogue(unittest.TestCase):
    # ---------- 刀1：<think> 剥离（4 场景） ----------
    def test_T1_pair_stripped(self):
        self.assertEqual(_m493132_strip_think("<think>abc</think>正文")[0], "正文")

    def test_T2_unclosed_discards_all(self):
        """★红线：未闭合不许保留原文 —— 正文为空 ⇒ parse_response 返回 None。"""
        _txt, _trunc = _m493132_strip_think("<think>abc")
        self.assertEqual(_txt, "")
        self.assertTrue(_trunc)

    def test_T3_plain_untouched(self):
        self.assertEqual(_m493132_strip_think("纯正文")[0], "纯正文")

    def test_T4_think_after_text(self):
        self.assertEqual(_m493132_strip_think("正文<think>abc</think>")[0], "正文")

    def test_T5_parse_response_returns_none_for_only_think(self):
        _a = OpenAICompatibleAdapter()
        _resp = {"choices": [{"message": {"content": "<think>半截思考"}}]}
        self.assertIsNone(_a.parse_response(_resp),
                          "只有半截思考 ⇒ 必须 None（不许把思考当正文）")
        _resp2 = {"choices": [{"message": {"content": "<think>x</think>真正文"}}]}
        self.assertEqual(_a.parse_response(_resp2), "真正文")

    # ---------- 刀3：深度裸词 + 认知词守卫 ----------
    def test_T6_cognitive_guard_present(self):
        _s = _read("nucleus/self_index/fastpath.py")
        self.assertIn("_M493132_COGNITIVE", _s)
        self.assertIn("思考|推理|逻辑|分析|原理|为什么|怎么|诊断|评估", _s)
        # 裸词 `深度` 必须被收紧为 `X深度`
        self.assertIn("队列深度|背压深度|积压深度|排队深度", _s)

    # ---------- 刀4：拒答裸词 → 长度判据（两处同改） ----------
    def test_T7_rhetorical_both_sites_updated(self):
        _s = _read("nucleus/self_index/fastpath.py")
        self.assertNotIn('re.search(r"重复|超长|长文本|反问", _q)', _s,
                         "裸词判据必须删除")
        self.assertEqual(_s.count("这段提问比较长，能否再具体一点（对象 + 想问什么）？"),
                         2, "两处措辞必须一致")
        self.assertIn("if len(_q) > 400:", _s)

    # ---------- 刀6：三处 assert 调用点 ----------
    def test_T8_assert_called_in_three_paths(self):
        _s = _read("nucleus/semantic/VectorStore.py")
        self.assertGreaterEqual(
            _s.count("self._assert_capacity_invariant()"), 3,
            "put/remove/flush 三处都要有调用（不含定义自身）")

    # ---------- 刀8：零命中场景（gate 开启 + 正交向量） ----------
    def test_T9_zero_hit_under_gate(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            _e0 = np.zeros(_DIM, dtype=np.float32)
            _e0[0] = 1.0
            _e1 = np.zeros(_DIM, dtype=np.float32)
            _e1[1] = 1.0
            _vs.put("a0", "t0", _e0)
            _vs.put("a1", "t1", _e1)
            # 关 gate：两条都在（正交项相似度 0 也返回）
            _all = _vs.search_by_vector(_e0.reshape(1, -1), top_k=5, apply_gate=False)
            self.assertEqual(len(_all), 2, _all)
            # 开 gate：正交项应被滤掉 ⇒ 零命中以外的只剩自命中
            _gated = _vs.search_by_vector(_e0.reshape(1, -1), top_k=5, apply_gate=True)
            _ids = [x[0] for x in _gated]
            self.assertNotIn("a1", _ids, f"正交向量不该通过门控: {_gated}")

    def test_T10_empty_store_zero_hit(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            _q = np.zeros(_DIM, dtype=np.float32)
            _q[0] = 1.0
            self.assertEqual(
                _vs.search_by_vector(_q.reshape(1, -1), top_k=5, apply_gate=True), [])

    # ---------- 刀2 / 刀5：静态断言 ----------
    def test_T11_deep_think_budget_key(self):
        import config
        self.assertEqual(config.REMOTE_API_CONFIG.get("deep_think_max_tokens"), 4096)
        _s = _read("organs/body/PulseLung.py")
        self.assertIn("deep_think_max_tokens", _s)
        self.assertIn("enable_thinking", _s)

    def test_T12_bridge_python_doc_not_optimized(self):
        """刀5：三处默认值必须仍是 312，且带「勿改 sys.executable」说明。"""
        _cfg = _read("config.py")
        self.assertIn("312 是语义/感官桥专用解释器", _cfg)
        self.assertIn("312 是必需（314t 无 fastembed）", _cfg)
        self.assertIn("勿改 sys.executable", _read(
            "nucleus/semantic/bridge_encoder.py"))
        self.assertIn("桥解释器=312 设计如此", _read(
            "nucleus/senses/sensory_bridge.py"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
