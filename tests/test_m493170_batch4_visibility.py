# -*- coding: utf-8 -*-
"""★493.170：B 类首批 32 条 debug 可见化的代表点验证（5 条）。

B 类判据：无安全副作用，只加 `level="debug"`（不升 warning，避免污染生产告警）。
本文件验证 5 个代表点在异常分支走到时**确实调用 silent_exc(level=debug)**。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus import diagnostics as DG  # noqa: E402
from nucleus import self_inspector as SI  # noqa: E402
import nucleus.self_awareness.quality_score_v2 as QS  # noqa: E402


class _Boom:
    def get_stats(self):
        raise RuntimeError("boom")


def _assert_debug(case, m):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertTrue(_kw.get("where"), "where 不得为空")


class TestM493170Batch4Visibility(unittest.TestCase):
    def test_01_full_diagnosis_pulse_branch(self):
        """`info_field.get_stats()` 抛错 ⇒ 记 issue 且发 debug。"""
        with mock.patch.object(DG, "silent_exc") as _se:
            _d = DG.FrameworkDiagnostics().get_full_diagnosis(info_field=_Boom())
        self.assertTrue(any("无法获取脉冲统计" in x for x in _d["issues"]))
        _assert_debug(self, _se)

    def test_02_full_diagnosis_knowledge_branch(self):
        """`node_pool.get_stats()` 抛错 ⇒ 记 warning 且发 debug。"""
        with mock.patch.object(DG, "silent_exc") as _se:
            _d = DG.FrameworkDiagnostics().get_full_diagnosis(node_pool=_Boom())
        self.assertTrue(any("无法获取知识统计" in x for x in _d["warnings"]))
        _assert_debug(self, _se)

    def test_03_quality_score_v2_fallback(self):
        """`evaluate_v2` 抛错 ⇒ score=None 且发 debug。"""
        with mock.patch.object(QS, "evaluate_v2", side_effect=RuntimeError("boom")), \
                mock.patch.object(DG, "silent_exc") as _se:
            _r = DG.FrameworkDiagnostics().get_quality_score_v2()
        self.assertIsNone(_r["score"])
        self.assertIn("error", _r)
        _assert_debug(self, _se)

    def test_04_read_file_lines_fallback(self):
        """文件不存在 ⇒ 返回 [] 且发 debug。"""
        _insp = object.__new__(SI.SelfInspector)
        with mock.patch.object(SI, "silent_exc") as _se:
            _v = _insp._read_file_lines(os.path.join(_ROOT, "no_such_dir_493170", "x.py"))
        self.assertEqual(_v, [])
        _assert_debug(self, _se)

    def test_05_get_info_by_field_failure(self):
        """字段 lambda 抛错 ⇒ 返回失败文案且发 debug。"""
        _insp = object.__new__(SI.SelfInspector)
        _insp.get_system_summary = mock.Mock(side_effect=RuntimeError("boom"))
        with mock.patch.object(SI, "silent_exc") as _se:
            _v = _insp.get_info_by_field("system_name")
        self.assertIn("获取信息失败", str(_v))
        _assert_debug(self, _se)


if __name__ == "__main__":
    unittest.main(verbosity=2)
