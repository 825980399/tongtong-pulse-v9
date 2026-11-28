# -*- coding: utf-8 -*-
"""★493.138 刀2：子代理协议自检 —— 锁死 137 踩过的两个坑。

① `{"prompt": ...}` 不含 op ⇒ exit 3（unknown op: None）
② 补 `op="llm"` 但产物缺 organ_spec 四字段 ⇒ exit 4
③ `op="echo"` 正向对照 ⇒ exit 0（证明白名单本身是通的）

**不调真实 HTTP**：② 必须 mock `nucleus.reasoning.channel_client.call_channel`。
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.reasoning import subagent_worker as _w


class TestM493138SubagentProtocol(unittest.TestCase):
    def test_01_prompt_only_is_unknown_op(self):
        """① 只给 prompt（137 的实际载荷）⇒ exit 3。"""
        _res, _code = _w.run_once({"task": {"prompt": "x"}})
        self.assertEqual(_code, 3, _res)
        self.assertIn("unknown op: None", str(_res.get("error", "")))

    def test_02_llm_without_schema_fields_is_exit4(self):
        """② op=llm + 任意文本 ⇒ 缺 organ_spec 四字段 ⇒ exit 4（mock，无 HTTP）。"""
        _fake = {"ok": True, "text": "随便一段话", "channel": "mock", "model": "m",
                 "usage": {}}
        with mock.patch("nucleus.reasoning.channel_client.call_channel",
                        return_value=_fake):
            _res, _code = _w.run_once({
                "task": {"op": "llm", "prompt": "x", "schema": "organ_spec"}})
        self.assertEqual(_code, 4, _res)
        self.assertTrue(_res.get("missing_fields"), _res)
        self.assertEqual(len(_res["missing_fields"]), 4, _res)

    def test_03_echo_is_ok(self):
        """③ op=echo 正向对照 ⇒ exit 0。"""
        _res, _code = _w.run_once({"task": {"op": "echo", "payload": "ok"}})
        self.assertEqual(_code, 0, _res)
        self.assertEqual(_res.get("echo"), "ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)
