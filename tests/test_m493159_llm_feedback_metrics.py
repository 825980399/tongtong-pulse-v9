# -*- coding: utf-8 -*-
"""★493.159 反向用例：350 映射明细 + LLM 指标接线 + 158 瑕疵。

1. 刀1：`map_verdict_to_entry` 同 file+type 多条 ⇒ ambiguous 且 candidates 列全
2. 刀2：`m49398_bump_llm` / `m49398_llm_stats` 计数与 reset
3. 刀2：`repair_with_distillation` 返回字典含 llm_attempted / llm_verified
4. 刀3：`_generate_fix_suggestion("comparison_with_none")` 含 "is None"
"""
from __future__ import annotations

import inspect
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.evolution import verify_feedback as vf
from nucleus.reasoning import SafeEvolutionExecutor as SEE


class TestM493159AmbiguousCandidates(unittest.TestCase):
    def test_01_ambiguous_lists_candidates(self):
        _entries = [
            {"dedup_key": "k1", "patch_id": "p1", "file": "a.py",
             "issue_type": "silent_exception", "generated_at": 3},
            {"dedup_key": "k2", "patch_id": "p2", "file": "a.py",
             "issue_type": "silent_exception", "generated_at": 2},
            {"dedup_key": "k3", "patch_id": "p3", "file": "a.py",
             "issue_type": "silent_exception", "generated_at": 1},
        ]
        _r = vf.map_verdict_to_entry(
            {"patch_id": "patch_llm_x", "file": "a.py",
             "issue_type": "silent_exception"}, _entries)
        self.assertEqual(_r["state"], "ambiguous", "仍须是 ambiguous（不猜）")
        self.assertEqual(len(_r["candidates"]), 3)
        self.assertEqual(_r["candidates_total"], 3)
        self.assertFalse(_r["candidates_truncated"])
        self.assertEqual({c["dedup_key"] for c in _r["candidates"]}, {"k1", "k2", "k3"})
        self.assertIn("不猜", _r["why"], "why 的『不猜』语义不能变")

    def test_02_candidates_capped_at_10(self):
        _entries = [{"dedup_key": f"k{i}", "patch_id": f"p{i}", "file": "a.py",
                     "issue_type": "silent_exception"} for i in range(15)]
        _r = vf.map_verdict_to_entry(
            {"patch_id": "patch_llm_x", "file": "a.py",
             "issue_type": "silent_exception"}, _entries)
        self.assertEqual(len(_r["candidates"]), 10, "上限 10 条")
        self.assertEqual(_r["candidates_total"], 15)
        self.assertTrue(_r["candidates_truncated"])


class TestM493159LlmMetrics(unittest.TestCase):
    def test_03_bump_and_reset(self):
        SEE.m49398_llm_stats(reset=True)
        self.assertEqual(SEE.m49398_llm_stats(), {"attempted": 0, "verified": 0})
        SEE.m49398_bump_llm("attempted")
        SEE.m49398_bump_llm("attempted")
        SEE.m49398_bump_llm("verified")
        _s = SEE.m49398_llm_stats()
        self.assertEqual(_s["attempted"], 2)
        self.assertEqual(_s["verified"], 1)
        self.assertEqual(SEE.m49398_llm_stats(reset=True)["attempted"], 2,
                         "reset=True 返回的是清零前的值")
        self.assertEqual(SEE.m49398_llm_stats(), {"attempted": 0, "verified": 0})

    def test_04_return_dict_has_llm_keys(self):
        _src = inspect.getsource(SEE.SafeEvolutionExecutor.repair_with_distillation)
        self.assertIn('"llm_attempted"', _src, "返回字典缺 llm_attempted")
        self.assertIn('"llm_verified"', _src, "返回字典缺 llm_verified")

    def test_05_funnel_writes_llm_keys(self):
        _src = inspect.getsource(SEE.SafeEvolutionExecutor.repair_with_distillation)
        _i = _src.find("_m463_rf.note(")
        self.assertGreater(_i, 0, "没找到 repair_funnel.note 调用")
        _blk = _src[_i:_i + 2000]
        self.assertIn('"llm_attempted"', _blk)
        self.assertIn('"llm_verified"', _blk)


class TestM493159FixSuggestion(unittest.TestCase):
    def test_06_comparison_with_none_has_specific_text(self):
        from nucleus.self_inspector import SelfInspector
        _i = object.__new__(SelfInspector)
        _txt = SelfInspector._generate_fix_suggestion(
            _i, "comparison_with_none", "a.py", "m", 10)
        self.assertIn("is None", _txt, f"建议应含 is None，实际: {_txt[:120]}")
        self.assertNotIn("请检查", _txt, "不应落通用 fallback")


if __name__ == "__main__":
    unittest.main(verbosity=2)
