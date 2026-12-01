# -*- coding: utf-8 -*-
"""★493.173：B 类续 31 条 debug 可见化的代表点验证（4 条）。

B 类判据：无安全副作用，只加 `level="debug"`。覆盖 SyntaxError / return_only / other 三种形态。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
import importlib  # noqa: E402
from organs.identity import PulseSelfAwareness as SA  # noqa: E402
from organs.motor import PulseLegs as LG  # noqa: E402
from nucleus.reasoning import SelfCalibrator as CAL  # noqa: E402
from tools import data_governance_m41 as DG  # noqa: E402

# ★包 __init__ 把 `TestGenerator` 重导出为类名 ⇒ 必须用 importlib 取模块本体
TG_MOD = importlib.import_module("nucleus.evolution.TestGenerator")


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493173Batch7Visibility(unittest.TestCase):
    def test_01_check_syntax_syntaxerror(self):
        """坏源码 ⇒ passed=False 且发 debug（SyntaxError 分支，异常类型未改）。"""
        _tg = object.__new__(TG_MOD.TestGenerator)
        with mock.patch.object(TG_MOD, "silent_exc") as _se:
            _r = _tg._check_syntax({"modified_code": "def broken(:"})
        self.assertFalse(_r["passed"])
        _assert_debug(self, _se, "_check_syntax")

    def test_02_evidence_conf_fallback(self):
        """校准器不可用 ⇒ 原值返回且发 debug（return_only）。"""
        with mock.patch.object(CAL, "evidence_confidence",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(SA, "silent_exc") as _se:
            _v = SA._evidence_conf(0.5)
        self.assertEqual(_v, 0.5)
        _assert_debug(self, _se, "_evidence_conf")

    def test_03_data_gov_cfg_fallback(self):
        """`import config` 失败 ⇒ 返回默认值且发 debug（return_only）。"""
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(DG, "silent_exc") as _se:
            _v = DG._cfg("SOME_KEY_493173", 7)
        self.assertEqual(_v, 7)
        _assert_debug(self, _se, "_cfg")

    def test_04_legs_pollution_config_bad_value(self):
        """`LEARNING_MIN_TOPIC_CHARS` 非数值 ⇒ 兜底且发 debug（other）。"""
        _legs = object.__new__(LG.PulseLegs)
        with mock.patch.object(config, "LEARNING_MIN_TOPIC_CHARS", "abc",
                               create=True), \
                mock.patch.object(LG, "silent_exc") as _se:
            _v = _legs._m49_is_dialog_pollution("这是一个足够长的测试主题文本")
        self.assertIn(_v, (True, False))
        _assert_debug(self, _se, "_m49_is_dialog_pollution")


if __name__ == "__main__":
    unittest.main(verbosity=2)
