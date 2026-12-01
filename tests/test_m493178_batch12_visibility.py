# -*- coding: utf-8 -*-
"""★493.178：大文件稀疏散点 11 条 debug 可见化的代表点验证（5 条）。

B 类判据：无安全副作用，只加 `level="debug"`。本批 6 个文件均已有模块级 silent_exc。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import importlib  # noqa: E402

import nucleus.field.InfoField as IF  # noqa: E402
import nucleus.mnemosyne.PulseSnapshot as PS  # noqa: E402
import organs.brain.PulseInnerWorld as IW  # noqa: E402

# ★包 __init__ 把 `SelfAwarenessEngine` 重导出为类名 ⇒ 必须 importlib 取模块本体
SAE = importlib.import_module("nucleus.self_awareness.SelfAwarenessEngine")


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493178Batch12Visibility(unittest.TestCase):
    def test_01_inner_world_config_fallback(self):
        """config 不可用 ⇒ 9 条兜底赋值生效且发 debug。"""
        _iw = object.__new__(IW.PulseInnerWorld)
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(IW, "silent_exc") as _se:
            _iw._load_inner_world_config()
        _assert_debug(self, _se, "_load_inner_world_config")
        self.assertTrue(_iw._identity_rules)
        self.assertEqual(_iw._cache_max, 1000)

    def test_02_last_organ_bad_ts(self):
        """坏时间戳 ⇒ continue 跳过该条且发 debug。"""
        _iw = object.__new__(IW.PulseInnerWorld)
        _iw._conversation_memory = [
            {"organ": "胃", "ts": "not-a-ts", "user_name": "用户"},
            {"organ": "肾", "ts": 1.0, "user_name": "用户"},
        ]
        with mock.patch.object(IW, "silent_exc") as _se:
            _iw.get_last_organ(user_name="用户", max_age_s=3600)
        _assert_debug(self, _se, "get_last_organ")

    def test_03_top_issues_bad_n(self):
        """`n="abc"` ⇒ `_limit=5` 且发 debug。"""
        _e = object.__new__(SAE.SelfAwarenessEngine)
        _e.get_latest_profile = mock.Mock(return_value=None)
        with mock.patch.object(SAE, "silent_exc") as _se:
            _v = _e.get_top_issues("abc")
        self.assertEqual(_v, [])
        _assert_debug(self, _se, "get_top_issues")

    def test_04_backpressure_queue_error(self):
        """池队列 qsize 抛错 ⇒ 深度记 -1 且发 debug。"""
        _f = object.__new__(IF.InfoField)
        _bad = mock.Mock()
        _bad._max_workers = 4
        _bad._work_queue.qsize.side_effect = RuntimeError("boom")
        _layers = (IF._PULSE_LAYER_L0, IF._PULSE_LAYER_L1, IF._PULSE_LAYER_L2, IF._PULSE_LAYER_L3)
        _f._layer_pools = {k: _bad for k in _layers}
        _f._layer_queue_limits = {}
        _f._layer_rejected_count = {}
        _f._m49364_per_organ = {}
        with mock.patch.object(IF, "silent_exc") as _se:
            _out = _f.get_backpressure_stats()
        self.assertEqual(_out[IF._PULSE_LAYER_L0]["queue_depth"], -1)
        _assert_debug(self, _se, "get_backpressure_stats")

    def test_05_parquet_by_level_import_error(self):
        """pyarrow 不可用 ⇒ 返回 [] 且发 debug。"""
        _s = object.__new__(PS.PulseSnapshot)
        _s.parquet_dir = os.path.join(_ROOT, "data", "no_such_parquet_493178")
        with mock.patch.dict(sys.modules, {"pyarrow": None, "pyarrow.parquet": None}), \
                mock.patch.object(PS, "silent_exc") as _se:
            _v = _s.load_parquet_by_level("L1")
        self.assertEqual(_v, [])
        _assert_debug(self, _se, "load_parquet_by_level")


if __name__ == "__main__":
    unittest.main(verbosity=2)
