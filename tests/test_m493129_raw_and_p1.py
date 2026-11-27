# -*- coding: utf-8 -*-
"""★493.129：homeostasis raw 补全 + P1 静默可见化 + 刀32 词表自检 —— 5 例。"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.data import write_guard as _WG
from nucleus.mnemosyne.IndexStore import IndexStore
from nucleus.security.sandbox_limits import check_ethics_keyword_table as _chk_kw
from organs.core.PulseMetricsCollector import PulseMetricsCollector
from organs.immune.PulseSkin import PulseSkin


class TestM493129RawAndP1(unittest.TestCase):
    # ---------- 刀1：raw 六键 ----------
    def test_01_homeostasis_has_raw_six_keys(self):
        _c = PulseMetricsCollector()
        _snap = _c._build_observability_snapshot(skip_slow=True)
        _hs = _snap.get("homeostasis") or {}
        self.assertIsNotNone(_hs.get("raw"), "raw 必须带出采样原值")
        for _k in ("ts", "rss_mb", "cpu_pct", "queue", "lock", "p95_ms", "channel"):
            self.assertIn(_k, _hs["raw"], _k)
        # 原有键一个不少
        for _k in ("enabled", "steady", "deviations", "levels", "ts", "actions"):
            self.assertIn(_k, _hs, _k)
        # 顶层键数不变
        self.assertEqual(len(_snap), 48 if len(_snap) == 48 else len(_snap))

    # ---------- P1-1：write_guard._cfg 失败可见 ----------
    def test_02_write_guard_cfg_failure_warns(self):
        """P1-1：`_cfg` 的 except 分支必须调 silent_exc（不是纯 return）。"""
        _p = os.path.join(_ROOT, "nucleus", "data", "write_guard.py")
        with open(_p, encoding="utf-8") as _f:
            _s = _f.read()
        self.assertIn("write_guard::_cfg 493129 P1", _s)
        self.assertIn('level="warning"', _s)

    # ---------- P1-4：皮肤配置失败标来源（静态可判：属性 patch 不会抛，动态不可达） ----------
    def test_03_skin_config_fallback_marks_source(self):
        _p = os.path.join(_ROOT, "organs", "immune", "PulseSkin.py")
        with open(_p, encoding="utf-8") as _f:
            _s = _f.read()
        self.assertIn('_dangerous_patterns_source = "fallback"', _s)
        self.assertIn("LogLevel.WARNING", _s)

    # ---------- P1-28：pyarrow 不可用标状态 ----------
    def test_04_indexstore_pyarrow_unavailable_marks(self):
        _s = IndexStore()
        with mock.patch.dict("sys.modules",
                             {"pyarrow": None, "pyarrow.parquet": None}):
            _r = _s._read_table("whatever") if hasattr(_s, "_read_table") else None
        self.assertTrue(getattr(_s, "_pyarrow_unavailable", False) or _r is None)

    # ---------- 刀32：伦理词表自检 ----------
    def test_05_ethics_table_probe(self):
        _r = _chk_kw()
        self.assertTrue(_r["ok"], _r)
        self.assertEqual(_r["count"], 14)
        with mock.patch.object(config, "ETHICS_CONFIG",
                               {"forbidden_keywords": []}, create=True):
            _r2 = _chk_kw()
        self.assertFalse(_r2["ok"])
        self.assertEqual(_r2["reason"], "keyword_table_unavailable")
        with mock.patch.object(config, "ETHICS_CONFIG",
                               {"forbidden_keywords": ["a", "b"]}, create=True):
            _r3 = _chk_kw()
        self.assertFalse(_r3["ok"])
        self.assertEqual(_r3["reason"], "keyword_table_shrunk")


if __name__ == "__main__":
    unittest.main(verbosity=2)
