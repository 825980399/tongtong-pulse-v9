# -*- coding: utf-8 -*-
"""★493.174：B 类续 56 条 debug 可见化的代表点验证（5 条）。

B 类判据：无安全副作用，只加 `level="debug"`。覆盖 return_only / other / continue_only 三种形态。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nucleus.knowledge_access_layer as KAL  # noqa: E402
import nucleus.chronos.TimeCore as TC  # noqa: E402
import nucleus.self_index.action_executor as AE  # noqa: E402
import nucleus.self_index.alias_labeler as AL  # noqa: E402
import organs.identity.PulseNarrativeSelf as PN  # noqa: E402


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493174Batch8Visibility(unittest.TestCase):
    def test_01_kal_cfg_int(self):
        """config 不可用 ⇒ 返回默认值且发 debug（return_only）。"""
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(KAL, "silent_exc") as _se:
            _v = KAL._cfg_int("SOME_KEY_493174", 11)
        self.assertEqual(_v, 11)
        _assert_debug(self, _se, "_cfg_int")

    def test_02_narrative_life_lessons_inner(self):
        """主题提炼抛错 ⇒ themes=[] 继续提炼且发 debug（other，内层 handler）。"""
        _n = object.__new__(PN.PulseNarrativeSelf)
        _n._narrative_events = list(range(6))
        _n._weekly_reports = []
        _n._extract_recent_themes = mock.Mock(side_effect=RuntimeError("boom"))
        _n._distill_life_lesson = mock.Mock(return_value="lessons")
        with mock.patch.object(PN, "silent_exc") as _se:
            _v = _n.get_life_lessons()
        self.assertEqual(_v, ["lessons"])
        _assert_debug(self, _se, "get_life_lessons")

    def test_03_timecore_build_payload_fallbacks(self):
        """时钟不可读 ⇒ 三个字段各自兜底且发 debug（3 个连续 handler）。"""
        _tc = object.__new__(TC.TimeCore)
        _tc._tick_count = 0
        _tc._start_monotonic = 0.0
        _tc._clock = mock.Mock()
        _tc._clock.now_readable.side_effect = RuntimeError("boom")
        _tc._clock.get_uptime_seconds.side_effect = RuntimeError("boom")
        _tc._clock.get_uptime_display.side_effect = RuntimeError("boom")
        _tc._clock.get_epoch_ns.side_effect = RuntimeError("boom")
        with mock.patch.object(TC, "silent_exc") as _se:
            _p = _tc._build_payload()
        self.assertIn("wall_clock", _p)
        self.assertTrue(_se.called)
        for _c in _se.call_args_list:
            self.assertEqual(_c.kwargs.get("level"), "debug")
        _wheres = [str(_c.kwargs.get("where")) for _c in _se.call_args_list]
        self.assertTrue(any("_build_payload.327" in w for w in _wheres), _wheres)
        self.assertTrue(any("_build_payload.332" in w for w in _wheres), _wheres)
        self.assertTrue(any("_build_payload.337" in w for w in _wheres), _wheres)

    def test_04_action_import_callable_continue(self):
        """坏模块名 / 缺属性 ⇒ continue 且发 debug（两处 continue_only）。"""
        with mock.patch.object(AE, "silent_exc") as _se1:
            _r1 = AE._import_callable("no_such_mod_493174.foo")
        self.assertIsNone(_r1[0])
        _assert_debug(self, _se1, "_import_callable")
        with mock.patch.object(AE, "silent_exc") as _se2:
            _r2 = AE._import_callable("json.no_such_attr_493174")
        self.assertIsNone(_r2[0])
        _assert_debug(self, _se2, "_import_callable")

    def test_05_alias_daily_stats_bad_ts(self):
        """坏 ts ⇒ 前缀切片兜底且发 debug（other）。"""
        with mock.patch.object(AL, "_iter_shadow_rows",
                               return_value=iter([{"ts": "not-a-timestamp"}])), \
                mock.patch.object(AL, "silent_exc") as _se:
            _s = AL.daily_stats(date="not-a-timestamp")
        self.assertEqual(_s.get("date"), "not-a-timestamp")
        _assert_debug(self, _se, "daily_stats")


if __name__ == "__main__":
    unittest.main(verbosity=2)
