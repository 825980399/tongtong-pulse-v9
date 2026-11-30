# -*- coding: utf-8 -*-
"""★493.165 刀2：PulseSkin 模式表来源可见（3 条）。

改前：只有 `except` 分支设 `_dangerous_patterns_source`，正常分支从不赋值
⇒ `get_stats()` 一引用就 AttributeError；且外界无法区分 config / 硬编码。
改后：正常分支标 `config` / `fallback_default`，异常分支 `fallback`，并一次性告警。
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
from organs.immune.PulseSkin import PulseSkin  # noqa: E402


class TestM493165SkinSource(unittest.TestCase):
    def test_01_normal_config_is_config(self):
        """正常 config ⇒ 两个来源字段都是 config，get_stats 不抛。"""
        _st = PulseSkin("皮肤").get_stats()
        self.assertEqual(_st["dangerous_patterns_source"], "config")
        self.assertEqual(_st["suspicious_patterns_source"], "config")

    def test_02_missing_key_is_fallback_default(self):
        """config 缺 `dangerous_patterns` 键 ⇒ fallback_default，字段齐全。"""
        with mock.patch.object(config, "SKIN_CONFIG", {}):
            _skin = PulseSkin("皮肤")
        _st = _skin.get_stats()
        self.assertEqual(_st["dangerous_patterns_source"], "fallback_default")
        self.assertEqual(_st["suspicious_patterns_source"], "fallback_default")
        self.assertGreater(_st["dangerous_patterns"], 0, "兜底表不许被删")

    def test_03_import_failure_fallback_and_warn_once(self):
        """import 失败 ⇒ fallback；降级告警只出现一次。"""
        with mock.patch.dict(sys.modules, {"config": None}):
            _skin = PulseSkin("皮肤")
        self.assertEqual(_skin.get_stats()["dangerous_patterns_source"], "fallback")
        self.assertTrue(_skin._degrade_warned, "降级必须留痕")
        _skin._log = mock.MagicMock()
        _skin._load_skin_config()
        _skin._load_skin_config()
        self.assertEqual(_skin._log.call_count, 0, "降级告警应只出一次")


if __name__ == "__main__":
    unittest.main(verbosity=2)
