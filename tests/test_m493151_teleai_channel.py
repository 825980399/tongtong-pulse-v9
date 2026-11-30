# -*- coding: utf-8 -*-
"""★493.151 反向用例：天翼星辰渠道接入 + 顺手清账。

刀1：字段 / 付费名单 / 顺序契约（已有渠道 priority 不动）
刀2：test_m493146 的 _mk_root 无 ResourceWarning
刀3：artifact_registry 的 task_ledger producer_hint 已改「无生产者」
"""
from __future__ import annotations

import ast
import os
import sys
import unittest
import warnings

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config


def _channels():
    return config.REMOTE_API_CHANNELS["default_channels"]


def _by_name(name):
    for _c in _channels():
        if _c.get("name") == name:
            return _c
    return None


class TestM493151TeleaiChannel(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_channel_fields(self):
        _c = _by_name("teleai-xing41-preview")
        self.assertIsNotNone(_c, "渠道未接入")
        self.assertEqual(_c["model"], "Xing4.1-Preview")
        self.assertIn("api-maas.teleai.com.cn", _c["api_url"])
        self.assertEqual(_c["priority"], 9, "免费档 priority=9")
        self.assertEqual(_c["adapter"], "openai_compatible")
        self.assertTrue(_c["enabled"])
        self.assertEqual(_c["quota_type"], "permanent_free")
        self.assertEqual(_c["quota_limit"], 1100000000, "11 亿免费额度")
        for _k in ("name", "model", "quota_type", "quota_limit", "api_url",
                   "api_key", "priority", "enabled", "adapter", "max_concurrent"):
            self.assertIn(_k, _c, f"缺字段 {_k}")

    def test_02_api_key_from_env_not_hardcoded(self):
        """★493.162 返工刀3：改判**源码文本**。

        原断言「运行时 `_c["api_key"]` 不含 sk-」在宿主注入真 key 时必红——
        运行时值有前缀是正常的，它证明不了「没有硬编码」。
        真正的硬编码是源码里写死字面量 ⇒ 与 152 的 test_03 同口径看 config.py 文本。
        """
        with open(os.path.join(_ROOT, "config.py"), encoding="utf-8") as _f:
            _src = _f.read()
        _i = _src.find('"name": "teleai-xing41-preview"')
        self.assertGreater(_i, 0, "源码里找不到天翼渠道")
        _j = _src.find('"name": "', _i + 10)
        _blk = _src[_i:_j if _j > 0 else _i + 2000]
        self.assertIn('os.environ.get("TELEAI_API_KEY"', _blk,
                      "api_key 行未从 TELEAI_API_KEY 读取（疑似硬编码）")
        self.assertNotIn('"api_key": "sk-', _blk, "api_key 出现明文 sk- 字面量")

    def test_03_not_in_paid_channels(self):
        """★任务书修订（2026-11-29）：天翼有 11 亿免费额度 ⇒ 免费渠道，**不进** PAID_CHANNELS。"""
        self.assertNotIn("teleai-xing41-preview", config.PAID_CHANNELS)
        self.assertIn("deepseek", config.PAID_CHANNELS)
        self.assertIn("scnet-tokenplan", config.PAID_CHANNELS)

    def test_04_existing_priorities_unchanged(self):
        """顺序契约：已有渠道 name→priority 不得被本批改动。"""
        self.assertEqual(_by_name("zhipu")["priority"], 8)
        self.assertEqual(_by_name("qianfan-ernie51")["priority"], 11)
        self.assertEqual(_by_name("deepseek")["priority"], 13)
        self.assertEqual(_by_name("scnet-tokenplan")["priority"], 13)
        self.assertEqual(_by_name("teleai-xing41-preview")["priority"], 9)

    def test_05_no_duplicate_names(self):
        _names = [c.get("name") for c in _channels()]
        self.assertEqual(len(_names), len(set(_names)), f"渠道名重复: {_names}")

    # ---------- 刀2 ----------
    def test_06_mk_root_no_resource_warning(self):
        """_mk_root 两处 open 必须进 with；ResourceWarning 当错误下真跑一次。"""
        import importlib.util
        from tempfile import TemporaryDirectory

        _p = os.path.join(_ROOT, "tests", "test_m493146_effect_verify_health.py")
        with open(_p, encoding="utf-8") as _f:
            _tree = ast.parse(_f.read(), filename=_p)
        _fn = [n for n in ast.walk(_tree)
               if isinstance(n, ast.FunctionDef) and n.name == "_mk_root"][0]
        _with_opens = sum(1 for _n in ast.walk(_fn) if isinstance(_n, ast.With)
                          and any("open" in ast.unparse(x.context_expr) for x in _n.items))
        self.assertGreaterEqual(_with_opens, 2, f"应有 2 处 with open，实际 {_with_opens}")
        for _n in ast.walk(_fn):
            if isinstance(_n, ast.Call) and getattr(_n.func, "attr", "") == "dump":
                if len(_n.args) >= 2 and isinstance(_n.args[1], ast.Call):
                    self.assertNotIn("open", ast.unparse(_n.args[1]),
                                     "json.dump 的 file 参数不得是裸 open()")

        _spec = importlib.util.spec_from_file_location("_m146mod", _p)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        with warnings.catch_warnings():
            warnings.simplefilter("error", ResourceWarning)
            with TemporaryDirectory() as _td:
                _mod._mk_root(_td, {"p": {"verified_at": 1.0}}, [{"id": "p"}])

    # ---------- 刀3 ----------
    def test_07_artifact_hint_updated(self):
        _p = os.path.join(_ROOT, "nucleus", "self_awareness", "artifact_registry.py")
        with open(_p, encoding="utf-8") as _f:
            _src = _f.read()
        self.assertIn("无生产者", _src, "producer_hint 未改成真实状态")
        self.assertNotIn('"producer_hint": "SafeEvolutionExecutor.task_ledger"', _src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
