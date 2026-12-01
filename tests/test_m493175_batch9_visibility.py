# -*- coding: utf-8 -*-
"""★493.175：B 类续 57 条 debug 可见化的代表点验证（5 条）。

B 类判据：无安全副作用，只加 `level="debug"`。含 3 个补 import 文件中的 2 个验证点。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nucleus.ContextFreshener as CF  # noqa: E402
import nucleus.data.path_utils as PU  # noqa: E402
import nucleus.evolution.AestheticJudge as AJ  # noqa: E402
import organs.core.PulseDeviceManager as PDM  # noqa: E402
import organs.core.PulseSystemManager as PSM  # noqa: E402
import utils.safe_hw_probe as SHP  # noqa: E402


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493175Batch9Visibility(unittest.TestCase):
    def test_01_device_manager_camera(self):
        """探测模块抛错 ⇒ ok=False 且发 debug（本批补 import 的文件）。"""
        _dm = object.__new__(PDM.PulseDeviceManager)
        with mock.patch.object(SHP, "safe_camera_devices",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(PDM, "silent_exc") as _se:
            _ok = _dm._detect_camera_available()
        self.assertFalse(_ok)
        _assert_debug(self, _se, "_detect_camera_available")

    def test_02_system_manager_command_not_found(self):
        """命令不存在 ⇒ FileNotFoundError 分支返回「命令未找到」+ debug。"""
        _sm = object.__new__(PSM.PulseSystemManager)
        with mock.patch.object(PSM, "silent_exc") as _se:
            _r = _sm._run_command(["definitely_no_such_cmd_493175"], timeout=5)
        self.assertFalse(_r["success"])
        self.assertEqual(_r["error"], "命令未找到")
        _assert_debug(self, _se, "_run_command")

    def test_03_context_freshener_age(self):
        """坏时间戳 ⇒ ts=0.0 → 返回 999.0 且发 debug（本批补 import 的文件）。"""
        with mock.patch.object(CF, "silent_exc") as _se:
            _v = CF.ContextFreshener._memory_age_days({"timestamp": "not-a-ts"})
        self.assertEqual(_v, 999.0)
        _assert_debug(self, _se, "_memory_age_days")

    def test_04_path_utils_bad_path(self):
        """非路径类型 ⇒ 原样返回且发 debug。"""
        with mock.patch.object(PU, "silent_exc") as _se:
            _v = PU.safe_relpath(object())
        self.assertIn("object", str(_v))
        _assert_debug(self, _se, "safe_relpath")

    def test_05_aesthetic_judge_syntax(self):
        """坏源码 ⇒ 语法校验失败且发 debug（SyntaxError 分支，本批补 import 的文件）。"""
        _aj = object.__new__(AJ.AestheticJudge)
        with mock.patch.object(AJ, "silent_exc") as _se:
            _ok, _why = _aj._check_syntax("def broken(:")
        self.assertFalse(_ok)
        self.assertTrue(_why)
        _assert_debug(self, _se, "_check_syntax")


if __name__ == "__main__":
    unittest.main(verbosity=2)
