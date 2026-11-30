# -*- coding: utf-8 -*-
"""★493.168 刀2：`_on_auto_save` 不得在 `save()` 返回 False 时记「完成」（3 条）。

改前：`self.snapshot.save()` / `save_l1()` 裸调用，L4319 无条件记 INFO「自动保存完成」
—— 返回 False 也报成功，比不记日志更坏。
改后：接返回值；pending_flush 优先（159 刀4 D-4 语义不变）；False ⇒ WARNING + auto_failed。
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.const import LogLevel  # noqa: E402
import main as _main  # noqa: E402


class _Snap:
    def __init__(self, ok: bool, pending: bool = False):
        self._ok = ok
        self.pending_flush = pending

    def save(self, force_full: bool = False) -> bool:
        return self._ok

    def save_l1(self) -> bool:
        return self._ok


class _FakeFramework:
    def __init__(self, snap):
        self.snapshot = snap
        self.logs = []

    def _log(self, level, msg, *a):
        self.logs.append((level, str(msg)))


def _call(snap):
    _f = _FakeFramework(snap)
    _r = _main.PulseFramework._on_auto_save(_f, None)
    return _r, _f.logs


class TestM493168SaveReturn(unittest.TestCase):
    def test_01_false_is_not_success(self):
        """save/save_l1 返回 False ⇒ auto_failed + WARNING，且**不得**记「完成」。"""
        _r, _logs = _call(_Snap(False))
        self.assertEqual(_r["status"], "auto_failed")
        _txt = " | ".join(m for _, m in _logs)
        self.assertTrue(any(lv == LogLevel.WARNING and "返回失败" in m
                            for lv, m in _logs), _txt)
        self.assertNotIn("自动保存完成", _txt)

    def test_02_true_is_success(self):
        """全 True ⇒ auto_saved + INFO「自动保存完成」。"""
        _r, _logs = _call(_Snap(True))
        self.assertEqual(_r["status"], "auto_saved")
        self.assertTrue(any(lv == LogLevel.INFO and "自动保存完成" in m
                            for lv, m in _logs))

    def test_03_pending_flush_still_deferred(self):
        """节流命中（pending_flush=True）仍走 auto_deferred，不报失败（159 D-4 语义不变）。"""
        _r, _logs = _call(_Snap(False, pending=True))
        self.assertEqual(_r["status"], "auto_deferred")
        self.assertFalse(any("返回失败" in m for _, m in _logs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
