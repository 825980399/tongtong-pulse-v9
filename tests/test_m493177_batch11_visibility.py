# -*- coding: utf-8 -*-
"""★493.177：B 类尾 62 条 debug 可见化的代表点验证（5 条）。

B 类判据：无安全副作用，只加 `level="debug"`。含 6 个补 import 文件中的 2 个验证点。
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
import nucleus.data.path_utils as PU  # noqa: E402
import nucleus.llm.call_recorder as CR  # noqa: E402
import nucleus.parsing.json_fault_tolerant as JFT  # noqa: E402
import organs.identity.PulsePersonalityKernel as PPK  # noqa: E402
from nucleus.reasoning import SelfCalibrator as CAL  # noqa: E402


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493177Batch11Visibility(unittest.TestCase):
    def test_01_config_active_channels(self):
        """`REMOTE_API_CHANNELS` 结构异常 ⇒ 返回 [] 且发 debug（config.py 唯一插入点）。"""
        with mock.patch.object(config, "REMOTE_API_CHANNELS", None), \
                mock.patch.object(config, "silent_exc") as _se:
            _v = config.get_active_channels()
        self.assertEqual(_v, [])
        _assert_debug(self, _se, "get_active_channels")

    def test_02_json_try_loads(self):
        """非法 JSON ⇒ (False, None) 且发 debug。"""
        with mock.patch.object(JFT, "silent_exc") as _se:
            _ok, _d = JFT._try_loads("{not json}")
        self.assertFalse(_ok)
        self.assertIsNone(_d)
        _assert_debug(self, _se, "_try_loads")

    def test_03_personality_evidence_conf(self):
        """校准器不可用 ⇒ 原值返回且发 debug（未改 import 的文件，原本已有 silent_exc）。"""
        with mock.patch.object(CAL, "evidence_confidence",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(PPK, "silent_exc") as _se:
            _v = PPK._evidence_conf(0.4)
        self.assertEqual(_v, 0.4)
        _assert_debug(self, _se, "_evidence_conf")

    def test_04_safe_relpath_typeerror(self):
        """`start` 非路径对象 ⇒ 回退绝对路径且发 debug（`(TypeError, OSError)` 分支）。"""
        _abs = os.path.abspath("a")
        with mock.patch.object(PU, "silent_exc") as _se:
            _v = PU.safe_relpath("a", start=object())
        self.assertEqual(_v, _abs)
        _assert_debug(self, _se, "safe_relpath")
        self.assertIn(".94", str(_se.call_args.kwargs.get("where")))

    def test_05_call_recorder_cfg(self):
        """`import config` 失败 ⇒ 返回默认值且发 debug。"""
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(CR, "silent_exc") as _se:
            _v = CR._cfg("SOME_KEY_493177", 9)
        self.assertEqual(_v, 9)
        _assert_debug(self, _se, "_cfg")


if __name__ == "__main__":
    unittest.main(verbosity=2)
