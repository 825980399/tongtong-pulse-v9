# -*- coding: utf-8 -*-
"""★493.171：B 类续 31 条 debug 可见化的代表点验证（4 条，覆盖 other/return/continue/器官）。

B 类判据：无安全副作用，只加 `level="debug"`；本文件验证异常分支走到时 `silent_exc` 被调用。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from nucleus.mnemosyne import PulseNodePool as NPM  # noqa: E402
from nucleus.self_index import learned_alias as LA  # noqa: E402
from organs.body import PulseStomach as PSM  # noqa: E402


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493171Batch5Visibility(unittest.TestCase):
    def test_01_m73_compare_thresholds_fallback(self):
        """config 阈值非数值 ⇒ 回落 (0.05,0.10,10) 且发 debug（other 形状）。"""
        _p = object.__new__(NPM.PulseNodePool)
        with mock.patch.object(config, "NEO4J_READ_COMPARE_WARN_THRESHOLD", "abc",
                               create=True), \
                mock.patch.object(NPM, "silent_exc") as _se:
            _v = _p._m73_compare_thresholds()
        self.assertEqual(_v, (0.05, 0.10, 10))
        _assert_debug(self, _se, "_m73_compare_thresholds")

    def test_02_days_since_returns_999(self):
        """日期非法 ⇒ 返回 999 且发 debug（return_only 形状）。"""
        with mock.patch.object(LA, "silent_exc") as _se:
            _v = LA._days_since("not-a-date")
        self.assertEqual(_v, 999)
        _assert_debug(self, _se, "_days_since")

    def test_03_dryrun_existing_keys_bad_json(self):
        """dryrun.jsonl 里出现坏 JSON ⇒ 跳过该行且发 debug（continue_only 形状）。"""
        _td = tempfile.mkdtemp(prefix="m493171_")
        _p = os.path.join(_td, "dryrun.jsonl")
        with open(_p, "w", encoding="utf-8") as _f:
            _f.write("{not-a-json-row}\n")
        with mock.patch.object(LA, "_dryrun_candidates_path", return_value=_p), \
                mock.patch.object(LA, "silent_exc") as _se:
            _keys = LA._dryrun_existing_keys()
        self.assertEqual(_keys, set())
        _assert_debug(self, _se, "_dryrun_existing_keys")

    def test_04_stomach_extract_keywords_config_failure(self):
        """`config.RUNTIME_PARAMS` 不可用 ⇒ 用默认参数且发 debug（器官侧）。"""
        _st = PSM.PulseStomach("胃")
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(PSM, "silent_exc") as _se:
            _kw = _st._extract_keywords("hello 世界 测试")
        self.assertIsInstance(_kw, list)
        _assert_debug(self, _se, "_extract_keywords")


if __name__ == "__main__":
    unittest.main(verbosity=2)
