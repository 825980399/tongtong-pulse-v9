# -*- coding: utf-8 -*-
"""★493.165 刀1：SandboxCore 空表 fail-closed（5 条）。

改前：`except Exception: forbidden_keywords = []` ⇒ 空表 ⇒ 全部 passed（fail-open）。
改后：词表不可读 / 长度 < 14 ⇒ blocked + L3 + keyword_table_unavailable。
"""
from __future__ import annotations

import importlib
import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from nucleus.security.SandboxCore import SandboxCore  # noqa: E402


class TestM493165SandboxFailClosed(unittest.TestCase):
    def test_01_empty_table_blocks(self):
        """词表被清空 ⇒ blocked + keyword_table_unavailable（不再放行）。"""
        with mock.patch.object(config, "ETHICS_CONFIG", {"forbidden_keywords": []}):
            _r = SandboxCore().adjudicate("print(1)")
        self.assertEqual(_r["verdict"], "blocked")
        self.assertEqual(_r["level"], "L3")
        self.assertIn("keyword_table_unavailable", _r["reason"])
        self.assertEqual(_r["threat_score"], 1.0)

    def test_02_normal_table_passes(self):
        """正常 14 词表 ⇒ 普通代码 passed。"""
        _r = SandboxCore().adjudicate("print(1)")
        self.assertEqual(_r["verdict"], "passed")
        self.assertEqual(_r["level"], "L1")

    def test_03_import_failure_blocks(self):
        """`import config` 失败 ⇒ blocked（异常本身进 blocked 分支）。"""
        with mock.patch.dict(sys.modules, {"config": None}):
            _r = SandboxCore().adjudicate("print(1)")
        self.assertEqual(_r["verdict"], "blocked")
        self.assertIn("keyword_table_unavailable", _r["reason"])

    def test_04_empty_content_still_passes(self):
        """空内容仍 passed（保持既有语义，不扩大成 blocked）。"""
        _r = SandboxCore().adjudicate("")
        self.assertEqual(_r["verdict"], "passed")
        self.assertEqual(_r["threat_score"], 0.0)

    def test_05_self_check_flag(self):
        """自检：正常 ⇒ ok True；空表 ⇒ False 且**不抛**。"""
        self.assertTrue(SandboxCore()._keyword_table_ok)
        with mock.patch.object(config, "ETHICS_CONFIG", {"forbidden_keywords": []}):
            _s = SandboxCore()          # 构造不得抛异常
        self.assertFalse(_s._keyword_table_ok)
        _st = _s.get_keyword_table_status()
        self.assertFalse(_st["ok"])
        self.assertEqual(_st["count"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
