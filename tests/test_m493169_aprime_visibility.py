# -*- coding: utf-8 -*-
"""★493.169：A′ 119 条 debug 可见化的代表点验证（5 条）。

验证方式：制造异常走进 except 分支 ⇒ 断言该模块的 `silent_exc` 被调用，
且 `level == "debug"`（A′ 明文不升 warning）。

覆盖 5 个代表点（任务书建议清单）：
  · semantic_cache.threshold（配置解析失败）
  · PulseSnapshot._snapshot_slow_threshold（config import 失败）
  · PulseLung._resolve_channel_timeout（timeout 非数值）
  · PulseController._get_headless_config（HEADLESS_BROWSER 非 dict）
  · InfoField._as_int（坏值转 int）
"""
from __future__ import annotations

import os
import sys
import types
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from nucleus.field import InfoField as IF_MOD  # noqa: E402
from nucleus.llm import semantic_cache as SC_MOD  # noqa: E402
from nucleus.mnemosyne import PulseSnapshot as PS_MOD  # noqa: E402
from organs.body import PulseLung as PL_MOD  # noqa: E402
from organs.motor import PulseController as PC_MOD  # noqa: E402


def _assert_debug(case, mock_obj):
    case.assertTrue(mock_obj.called, "silent_exc 未被调用")
    _kw = mock_obj.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"A′ 必须 debug，实际 {_kw}")
    case.assertTrue(_kw.get("where"), "where 不得为空")


class TestM493169APrimeVisibility(unittest.TestCase):
    def test_01_semantic_cache_threshold(self):
        """配置解析抛异常 ⇒ threshold 回落默认值且发 debug。"""
        _c = object.__new__(SC_MOD.SemanticCache)
        with mock.patch.object(SC_MOD, "_cfg", side_effect=RuntimeError("boom")), \
                mock.patch.object(SC_MOD, "silent_exc") as _se:
            _v = _c.threshold()
        self.assertEqual(_v, SC_MOD.DEFAULT_THRESHOLD)
        _assert_debug(self, _se)

    def test_02_pulse_snapshot_slow_threshold(self):
        """`import config` 失败 ⇒ 回落默认阈值且发 debug。"""
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(PS_MOD, "silent_exc") as _se:
            _v = PS_MOD._snapshot_slow_threshold()
        self.assertEqual(_v, float(PS_MOD.SNAPSHOT_SLOW_SAVE_THRESHOLD))
        _assert_debug(self, _se)

    def test_03_pulselung_channel_timeout(self):
        """`timeout` 非数值 ⇒ 用全局超时且发 debug。"""
        _cfg = types.SimpleNamespace(
            REMOTE_API_CHANNELS={"health": {"channel_timeout": 30}},
            ENABLE_CHANNEL_TIMEOUT_OVERRIDE=True)
        with mock.patch.object(PL_MOD, "silent_exc") as _se:
            _v = PL_MOD.PulseLung._resolve_channel_timeout({"timeout": "abc"}, _cfg)
        self.assertEqual(_v, 30.0)
        _assert_debug(self, _se)

    def test_04_pulsecontroller_headless_config(self):
        """`HEADLESS_BROWSER` 非 dict ⇒ 返回默认值且发 debug。"""
        _pc = object.__new__(PC_MOD.PulseController)
        with mock.patch.object(config, "HEADLESS_BROWSER", 123, create=True), \
                mock.patch.object(PC_MOD, "silent_exc") as _se:
            _v = _pc._get_headless_config("window_size", "1280x720")
        self.assertEqual(_v, "1280x720")
        _assert_debug(self, _se)

    def test_05_infofield_as_int(self):
        """坏值转 int ⇒ 返回默认值且发 debug。"""
        with mock.patch.object(IF_MOD, "silent_exc") as _se:
            _v = IF_MOD.InfoField._as_int("not-a-number", 7)
        self.assertEqual(_v, 7)
        _assert_debug(self, _se)


if __name__ == "__main__":
    unittest.main(verbosity=2)
