# -*- coding: utf-8 -*-
"""★493.123 刀1（M-7-A）：degrade 后观察期自动 recover —— 5 例。

真实例化 `PulseSystemManager()`，走**真实入口** `_dispatch_organ_action`
（不是直接调 `_m7a_do_recover`）。

⚠ 事实：`SUSPENDED` 当前无任何消费者 ⇒ 本改动**不改变运行行为**，
只补「状态机闭环 + 审计留痕」。
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import OrganStatus
from organs.core.PulseSystemManager import PulseSystemManager


class _FakeOrgan:
    """最小器官：只实现 degrade / recover / status / is_available。"""

    def __init__(self):
        self.status = OrganStatus.RUNNING
        self.degraded = 0
        self.recovered = 0

    def degrade(self, reason: str = ""):
        self.status = OrganStatus.SUSPENDED
        self.degraded += 1

    def recover(self):
        if self.status == OrganStatus.SUSPENDED:
            self.status = OrganStatus.RUNNING
        self.recovered += 1

    def is_available(self) -> bool:
        return True


class _FakeFramework:
    def __init__(self, organs: dict):
        self.organs = organs


def _mk_mgr(organ_name: str = "TestOrgan"):
    """真实例化 + 假 framework/器官；返回 (mgr, organ, logs)。"""
    _logs: list = []
    _mgr = PulseSystemManager()
    _organ = _FakeOrgan()
    _mgr.framework = _FakeFramework({organ_name: _organ})
    _mgr._running = True
    _mgr._log = lambda level, msg, *a, **k: _logs.append(str(msg))
    return _mgr, _organ, _logs


def _degrade(_mgr, _name="TestOrgan", _level=3):
    """走真实入口；先清防抖状态，保证同用例内多次调用都真的执行。"""
    _mgr._escalation_action_state.pop(_name, None)
    return _mgr._dispatch_organ_action(_name, _level, "degrade")


class TestM493123M7A(unittest.TestCase):
    def test_01_degrade_then_auto_recover(self):
        """开关 True + 0.05s 观察期 ⇒ 0.15s 后器官回到 RUNNING 且日志含「结果=已恢复」。"""
        _mgr, _organ, _logs = _mk_mgr()
        with mock.patch.object(config, "M493123_RECOVER_OBSERVE_SEC", 0.05,
                               create=True), \
                mock.patch.object(config,
                                  "ENABLE_M493123_AUTO_RECOVER_AFTER_DEGRADE",
                                  True, create=True):
            self.assertEqual(_degrade(_mgr), "degraded")
            self.assertEqual(_organ.status, OrganStatus.SUSPENDED)
            time.sleep(0.15)
        self.assertEqual(_organ.status, OrganStatus.RUNNING)
        self.assertTrue(any("[M-7-A 自动恢复]" in x for x in _logs), _logs)
        self.assertTrue(any("结果=已恢复" in x for x in _logs), _logs)
        self.assertEqual(_mgr._m7a_pending, {})

    def test_02_repeat_degrade_keeps_one_timer(self):
        """同器官连续两次 degrade ⇒ `_m7a_pending` 长度恒 1，旧 Timer 被 cancel。"""
        _mgr, _organ, _ = _mk_mgr()
        with mock.patch.object(config, "M493123_RECOVER_OBSERVE_SEC", 5.0,
                               create=True), \
                mock.patch.object(config,
                                  "ENABLE_M493123_AUTO_RECOVER_AFTER_DEGRADE",
                                  True, create=True):
            _degrade(_mgr)
            _first = _mgr._m7a_pending.get("TestOrgan")
            self.assertIsNotNone(_first)
            _degrade(_mgr)
            self.assertEqual(len(_mgr._m7a_pending), 1)
            self.assertIsNot(_mgr._m7a_pending.get("TestOrgan"), _first)
        # 清理未触发的 Timer
        for _t in list(_mgr._m7a_pending.values()):
            _t.cancel()

    def test_03_already_recovered_only_debug(self):
        """回调前手动 recover ⇒ 回调只写 DEBUG、不写 WARNING、不抛、pending 清空。"""
        _mgr, _organ, _logs = _mk_mgr()
        with mock.patch.object(config, "M493123_RECOVER_OBSERVE_SEC", 0.05,
                               create=True), \
                mock.patch.object(config,
                                  "ENABLE_M493123_AUTO_RECOVER_AFTER_DEGRADE",
                                  True, create=True):
            _degrade(_mgr)
            _organ.recover()                 # 他处先恢复
            _logs.clear()
            time.sleep(0.15)
        self.assertEqual(_mgr._m7a_pending, {})
        self.assertFalse(any("结果=已恢复" in x for x in _logs), _logs)
        self.assertTrue(any("非 SUSPENDED" in x for x in _logs), _logs)

    def test_04_not_running_returns_silently(self):
        """`_running=False` + `framework=None` ⇒ 回调立即返回、不抛。"""
        _mgr = PulseSystemManager()
        _mgr.framework = None
        _mgr._running = False
        try:
            _mgr._m7a_do_recover("Ghost")
        except Exception as _e:
            self.fail(f"不应抛异常: {type(_e).__name__}: {_e}")
        self.assertEqual(_mgr._m7a_pending, {})

    def test_05_switch_off_keeps_empty(self):
        """开关 False ⇒ `_m7a_pending` 恒空、无 WARNING 日志。"""
        _mgr, _organ, _logs = _mk_mgr()
        with mock.patch.object(config,
                               "ENABLE_M493123_AUTO_RECOVER_AFTER_DEGRADE",
                               False, create=True):
            self.assertEqual(_degrade(_mgr), "degraded")
            time.sleep(0.1)
        self.assertEqual(_mgr._m7a_pending, {})
        self.assertEqual(_organ.status, OrganStatus.SUSPENDED)
        self.assertFalse(any("[M-7-A 自动恢复]" in x for x in _logs), _logs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
