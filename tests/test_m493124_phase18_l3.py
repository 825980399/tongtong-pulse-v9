# -*- coding: utf-8 -*-
"""★493.124 刀1：PHASE18 白名单加 `l3` —— 2 例。

⚠ **口径**：本测试验的是"**文件改对了**"（新进程 import 新 config），
**不代表活体已生效**（活体进程内还是旧 `config`，要等下次重启）。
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
from nucleus.telemetry import phase18_signals as _P18  # noqa: E402


class TestM493124Phase18L3(unittest.TestCase):
    def test_01_whitelist_contains_l3(self):
        """白名单含 `l3` ⇒ `_l3_group_enabled()` 为 True。"""
        self.assertIn("l3", str(config.PHASE18_SIGNAL_GROUPS).split(","))
        self.assertTrue(_P18._l3_group_enabled())

    def test_02_old_whitelist_returns_false(self):
        """回归保护：monkeypatch 成不含 l3 的旧串 ⇒ False。"""
        _old = "evolution,reasoning,strategy,knowledge"
        with mock.patch.object(config, "PHASE18_SIGNAL_GROUPS", _old,
                               create=True):
            self.assertFalse(_P18._l3_group_enabled())


if __name__ == "__main__":
    unittest.main(verbosity=2)
