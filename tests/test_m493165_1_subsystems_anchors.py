# -*- coding: utf-8 -*-
"""★493.165.1：subsystems 两个 health 锚点接线（5 条）。

锚点：
  · `subsystems.sandbox.keyword_table` ← `sandbox_limits.check_ethics_keyword_table()`
  · `subsystems.skin.rules_source`     ← `sandbox_limits.get_skin_rules_source()`
    （`PulseSkin._load_skin_config` 写入，快照只读）

真实例化 `PulseMetricsCollector()`，调真实入口 `_build_observability_snapshot`。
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
from nucleus.security.SandboxCore import SandboxCore  # noqa: E402
from nucleus.security.sandbox_limits import (  # noqa: E402
    get_skin_rules_source,
    set_skin_rules_source,
)
from organs.core.PulseMetricsCollector import PulseMetricsCollector  # noqa: E402
from organs.immune.PulseSkin import PulseSkin  # noqa: E402


class TestM4931651SubsystemsAnchors(unittest.TestCase):
    def test_01_sandbox_keyword_table_anchor(self):
        """正常 config ⇒ 锚点精确等于 {ok:True,count:14,reason:""}。"""
        _snap = PulseMetricsCollector()._build_observability_snapshot(skip_slow=True)
        self.assertEqual(_snap["subsystems"]["sandbox"]["keyword_table"],
                         {"ok": True, "count": 14, "reason": ""})

    def test_02_skin_rules_source_anchor(self):
        """正常 config ⇒ 皮肤锚点为 config（PulseSkin 装配后写入模块级状态）。"""
        PulseSkin("皮肤")
        _snap = PulseMetricsCollector()._build_observability_snapshot(skip_slow=True)
        self.assertEqual(_snap["subsystems"]["skin"]["rules_source"], "config")

    def test_03_empty_table_links_both_sides(self):
        """词表置空 ⇒ 锚点 ok False 且 adjudicate 同步 blocked（两处判据联动）。"""
        _c = PulseMetricsCollector()
        with mock.patch.object(config, "ETHICS_CONFIG", {"forbidden_keywords": []}):
            _snap = _c._build_observability_snapshot(skip_slow=True)
            _kt = _snap["subsystems"]["sandbox"]["keyword_table"]
            _r = SandboxCore().adjudicate("print(1)")
        self.assertFalse(_kt["ok"])
        self.assertTrue(_kt["reason"], "失败必须给 reason")
        self.assertEqual(_r["verdict"], "blocked")

    def test_04_skin_source_copy_semantics(self):
        """set/get 往返一致，且改返回值不影响内部（副本语义）。"""
        set_skin_rules_source("fallback", "fallback")
        _r = get_skin_rules_source()
        self.assertEqual(_r["dangerous"], "fallback")
        self.assertEqual(_r["suspicious"], "fallback")
        _r["dangerous"] = "mutated"
        self.assertEqual(get_skin_rules_source()["dangerous"], "fallback")

    def test_05_switch_off_no_subsystems(self):
        """`ENABLE_M493123_SUBSYSTEM_STATS=False` ⇒ 整个 subsystems 键不出现。"""
        _c = PulseMetricsCollector()
        with mock.patch.object(config, "ENABLE_M493123_SUBSYSTEM_STATS", False,
                               create=True):
            _snap = _c._build_observability_snapshot(skip_slow=True)
        self.assertNotIn("subsystems", _snap)


if __name__ == "__main__":
    unittest.main(verbosity=2)
