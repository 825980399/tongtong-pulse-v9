# -*- coding: utf-8 -*-
"""★493.172：B 类续 29 条 debug 可见化的代表点验证（4 条）。

B 类判据：无安全副作用，只加 `level="debug"`；含本批唯一非日志改动
（`pulse_inner_world_support.py` 模块级 import）的验证点。
"""
from __future__ import annotations

import io
import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from functions import health_ui as HU  # noqa: E402
from organs.brain import PulseSubconscious as SC  # noqa: E402
from organs.brain import pulse_inner_world_support as IWS  # noqa: E402
from tools import benchmark_hot_cold_faiss_kal as BM  # noqa: E402
import nucleus.LLMDependencyMetrics as LDM  # noqa: E402


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class _FakeHandler:
    """HealthHandler 的最小替身（只需要 send_* 与 wfile）。"""

    def __init__(self):
        self.wfile = io.BytesIO()

    def send_response(self, code):
        return None

    def send_header(self, *a):
        return None

    def end_headers(self):
        return None


class TestM493172Batch6Visibility(unittest.TestCase):
    def test_01_health_ui_llmdep_failure(self):
        """LLM 依赖度量不可用 ⇒ 返回空对象且发 debug（other 形状）。"""
        _h = _FakeHandler()
        with mock.patch.object(LDM, "get_dependency_snapshot",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(HU, "silent_exc") as _se:
            HU.HealthHandler._serve_llmdep(_h)
        _assert_debug(self, _se, "_serve_llmdep")
        self.assertIn(b"{}", _h.wfile.getvalue())

    def test_02_subconscious_config_safe_fallback(self):
        """`import config` 失败 ⇒ 返回 {} 且发 debug（return_only 形状）。"""
        _sc = object.__new__(SC.PulseSubconscious)
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(SC, "silent_exc") as _se:
            _v = _sc._load_subconscious_config_safe()
        self.assertEqual(_v, {})
        _assert_debug(self, _se, "_load_subconscious_config_safe")

    def test_03_support_emotion_modulation_fallback(self):
        """情绪 provider 抛错 ⇒ 回落默认系数且发 debug（新补模块级 import 的验证点）。"""
        _iw = object.__new__(IWS.PulseInnerWorldSupportMixin)
        _iw._current_emotion_provider = None
        _iw._emotion_intensity_provider = None
        _iw._call_provider = mock.Mock(side_effect=RuntimeError("boom"))
        with mock.patch.object(IWS, "silent_exc") as _se:
            _v = _iw._get_emotion_modulation()
        self.assertEqual(_v, {"resonance_threshold_factor": 1.0,
                              "match_relevance_factor": 1.0})
        _assert_debug(self, _se, "_get_emotion_modulation")

    def test_04_benchmark_config_snapshot_fallback(self):
        """benchmark 读不到 config ⇒ 返回 error 且发 debug（return_only 形状）。"""
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(BM, "silent_exc") as _se:
            _v = BM._config_snapshot()
        self.assertIn("error", _v)
        _assert_debug(self, _se, "_config_snapshot")


if __name__ == "__main__":
    unittest.main(verbosity=2)
