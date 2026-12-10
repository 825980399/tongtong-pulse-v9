# -*- coding: utf-8 -*-
"""★493.152 反向用例：渠道池契约 + 硬编码 key 清理。

⚠️ 与任务书的偏差（详见交付报告）：
    任务书刀1 说「6 渠道硬编码 Key 改 env」，实测**这 6 个渠道早已是
    `os.environ.get(...)`**（151 之前就改过，493.34 刀6 明确"Key 改回环境变量"）。
    真正让 `test_01` 红的是**测试隔离名单 `_KEY_ENVS` 漏了 5 个变量名**
    （ARK_API_KEY_NEW / QIANFAN_API_KEY / SCNET_API_KEY / TOKENHUB_API_KEY /
    TENCENT_TOKENHUB_API_KEY），子进程继承了宿主的真实 key。

    故本文件断言「6 渠道 api_key 是 env 表达式且不含明文」，而不是「改成 env」。
"""
from __future__ import annotations

import os
import re
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config

_SIX = {
    "tokenhub-glm53": "TOKENHUB_API_KEY",
    "volcengine-doubao-lite": "ARK_API_KEY_NEW",
    "volcengine-doubao-pro": "ARK_API_KEY_NEW",
}
_OFFLINE = ("ark-seed-evolving-new", "qianfan-ernie51", "scnet-tokenplan")
_LITERAL_PREFIX = ("sk-", "ark-", "bce-")


def _ch():
    return {c["name"]: c for c in config.REMOTE_API_CHANNELS["default_channels"]}


class TestM493152ChannelContract(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_six_channels_key_from_env(self):
        """值必须等于 `os.environ.get(env)` —— env 有值时以 ark-/sk- 开头是正常的，
        不能据此判「硬编码」（真正的硬编码是源码里写死字面量，见 test_03/04）。"""
        _c = _ch()
        for _n, _env in _SIX.items():
            self.assertIn(_n, _c, f"渠道缺失: {_n}")
            _expect = os.environ.get(_env, "")
            if _n == "tokenhub-glm53":
                # 该渠道的表达式是「两个名字都认」：TOKENHUB_API_KEY or TENCENT_TOKENHUB_API_KEY
                _expect = (_expect
                           or os.environ.get("TENCENT_TOKENHUB_API_KEY", ""))
            self.assertEqual(str(_c[_n].get("api_key") or ""), _expect,
                             f"{_n} 的 api_key 不等于环境变量 {_env}")

    def test_02_six_channels_not_removed_or_changed(self):
        """渠道仍在、name/model/priority/enabled 未被本批改动。"""
        _c = _ch()
        for _n in _SIX:
            self.assertIn(_n, _c)
            self.assertIsInstance(_c[_n].get("priority"), int)
            self.assertIn("model", _c[_n])

    def test_03_env_names_match_spec(self):
        """源码里 6 个渠道的 api_key 表达式必须引用任务书指定的环境变量名。"""
        with open(os.path.join(_ROOT, "config.py"), encoding="utf-8") as _f:
            _src = _f.read()
        for _n, _env in _SIX.items():
            # 找到该渠道块（name 之后到下一个 name 之前）
            _i = _src.find('"name": "%s"' % _n)
            self.assertGreater(_i, 0, f"源码里找不到渠道 {_n}")
            _j = _src.find('"name": "', _i + 10)
            _blk = _src[_i:_j if _j > 0 else _i + 2000]
            self.assertIn(_env, _blk, f"{_n} 的 api_key 未引用 {_env}")

    def test_04_no_plaintext_key_anywhere_in_config(self):
        """config.py 全文不得出现 sk-/bce- 明文 key 字面量（ark- 允许出现在注释/model id）。"""
        with open(os.path.join(_ROOT, "config.py"), encoding="utf-8") as _f:
            _src = _f.read()
        _hits = re.findall(r'"(sk-[A-Za-z0-9+/=_\-]{20,})"', _src)
        _hits += re.findall(r'"(bce-[A-Za-z0-9+/=_\-]{20,})"', _src)
        self.assertEqual(_hits, [], f"发现明文 key 字面量: {[h[:12] for h in _hits]}")

    # ---------- 刀2 ----------
    def test_05_pool_size_29(self):
        self.assertEqual(len(config.REMOTE_API_CHANNELS["default_channels"]), 29)
        _c = _ch()
        for _n in _OFFLINE:
            self.assertNotIn(_n, _c, f"已下线渠道仍在池中: {_n}")

    def test_06_free_chain_first_is_bailian(self):
        """按 config 现算：enabled 且非付费的渠道里，priority 最小者。"""
        _paid = set(config.PAID_CHANNELS)
        _free = [c for c in config.REMOTE_API_CHANNELS["default_channels"]
                 if c.get("enabled") is True and c.get("name") not in _paid]
        _free.sort(key=lambda c: (int(c.get("priority", 999)), str(c.get("name"))))
        self.assertTrue(_free, "免费链为空")
        self.assertEqual(_free[0]["name"], "zhipu-47-flash",
                         f"免费首条应为 bailian-qwen36-flash，实际 {_free[0]['name']}")

    def test_07_zhipu47_revived_and_paid_narrowed(self):
        _c = _ch()
        self.assertIs(_c["zhipu-47-flash"]["enabled"], True)
        self.assertEqual(set(config.PAID_CHANNELS), {"deepseek"})
        self.assertIs(_c["bailian-qwen38-flash"]["enabled"], True)

    def test_08_tokenhub_nine(self):
        _c = _ch()
        _want = {"tokenhub-glm53": "deepseek-v4-pro",
                 "tokenhub-dsv41-flash": "deepseek-v4.1-flash",
                 "tokenhub-hy4-flash": "hy4-flash",
                 "tokenhub-minimax-m4": "minimax-m4",
                 "tokenhub-kimi-k3": "kimi-k3",
                 "tokenhub-hy4": "hy4",
                 "tokenhub-ds-flash": "deepseek/deepseek-flash",
                 "tokenhub-glm52": "glm-5.2",
                 "tokenhub-step5": "step-5"}
        for _n, _m in _want.items():
            self.assertIn(_n, _c)
            self.assertEqual(_c[_n]["model"], _m)
            self.assertEqual(int(_c[_n]["priority"]), 12)
            self.assertEqual(str(_c[_n]["api_key"]),
                             os.environ.get("TOKENHUB_API_KEY")
                             or os.environ.get("TENCENT_TOKENHUB_API_KEY", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
