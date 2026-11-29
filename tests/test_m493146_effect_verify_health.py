# -*- coding: utf-8 -*-
"""★493.146 反向用例：effect_verify 三时钟 + idle 状态机。

三态：
  有 apply 无 verify → stale
  无 apply（或很久没 apply）→ idle / stale=False
  有 apply 有 verify → ok
另含：真实数据应报 idle（不再误报 stale）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.evolution import effect_verify_health as h


def _mk_root(tmp: str, verdicts: dict, history: list) -> None:
    os.makedirs(os.path.join(tmp, "evolution"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "patches"), exist_ok=True)
    with open(os.path.join(tmp, "evolution", "effect_verify.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"updated": time.time(), "verdicts": verdicts}, _f, ensure_ascii=False)
    with open(os.path.join(tmp, "patches", "patch_history.json"), "w",
              encoding="utf-8") as _f:
        json.dump(history, _f, ensure_ascii=False)


class TestM493146EffectVerifyHealth(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = self._tmp.name
        h.set_data_dir(self._root)

    def tearDown(self):
        h.set_data_dir(None)
        self._tmp.cleanup()

    def test_01_apply_without_verify_is_stale(self):
        _now = time.time()
        _mk_root(self._root,
                 verdicts={"p0": {"verified_at": _now - 7200, "reconciled": False}},
                 history=[{"id": "p0", "applied": True, "applied_at": _now - 60}])
        _s = h.stale_info(now=_now)
        self.assertEqual(_s["state"], "stale", _s)
        self.assertTrue(_s["stale"])
        self.assertFalse(_s["idle"])
        self.assertEqual(_s["reason"], "apply_without_verify")

    def test_02_no_apply_is_idle(self):
        _now = time.time()
        _mk_root(self._root, verdicts={}, history=[])
        _s = h.stale_info(now=_now)
        self.assertEqual(_s["state"], "idle", _s)
        self.assertFalse(_s["stale"])
        self.assertTrue(_s["idle"])
        self.assertEqual(_s["reason"], "no_apply_ever")

    def test_03_old_apply_is_idle_not_stale(self):
        _now = time.time()
        _mk_root(self._root,
                 verdicts={},
                 history=[{"id": "p0", "applied": True, "applied_at": _now - 8 * 86400}])
        _s = h.stale_info(now=_now)
        self.assertEqual(_s["state"], "idle", _s)
        self.assertFalse(_s["stale"])
        self.assertEqual(_s["reason"], "no_recent_apply")
        # idle 时分级必须是 ok（不报警）
        self.assertEqual(h.stale_level(now=_now), "ok")

    def test_04_apply_then_verify_is_ok(self):
        _now = time.time()
        _mk_root(self._root,
                 verdicts={"p0": {"verified_at": _now - 30, "reconciled": False}},
                 history=[{"id": "p0", "applied": True, "applied_at": _now - 600}])
        _s = h.stale_info(now=_now)
        self.assertEqual(_s["state"], "ok", _s)
        self.assertFalse(_s["stale"])
        self.assertFalse(_s["idle"])

    def test_05_reconcile_only_does_not_count_as_verify(self):
        """reconcile 批量补记（reconciled=True）不能顶替正常 verify。"""
        _now = time.time()
        _mk_root(self._root,
                 verdicts={"p0": {"verified_at": _now - 60, "reconciled": True}},
                 history=[{"id": "p0", "applied": True, "applied_at": _now - 3600}])
        _s = h.stale_info(now=_now)
        self.assertEqual(_s["state"], "stale", _s)
        self.assertIsNotNone(_s["last_reconcile_ts"])
        self.assertLess(_s["last_normal_verify_ts"] or 0, _s["last_apply_ts"])

    def test_06_snapshot_block_has_new_fields(self):
        _now = time.time()
        _mk_root(self._root, verdicts={}, history=[])
        _b = h.snapshot_block(now=_now)
        for _k in ("effect_verify_idle", "last_apply_ts",
                   "last_normal_verify_ts", "last_reconcile_ts"):
            self.assertIn(_k, _b)

    def test_07_real_data_is_idle(self):
        """真实数据（不 mock）：当前仓库应报 idle / stale=False。"""
        h.set_data_dir(None)
        _s = h.stale_info()
        self.assertEqual(_s["state"], "idle", _s)
        self.assertFalse(_s["stale"])
        self.assertIsNotNone(_s["last_apply_ts"], "应从 patch_history.json 读到 last_apply_ts")
        self.assertIsNotNone(_s["last_reconcile_ts"],
                             "应能辨认出 11-26 的 reconcile 批量补记")


if __name__ == "__main__":
    unittest.main(verbosity=2)
