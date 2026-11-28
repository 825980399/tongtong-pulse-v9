# -*- coding: utf-8 -*-
"""★493.144 刀3 反向用例：常驻 HTTP 失败回退按需 spawn + _FAIL_LIMIT 不抛。"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.senses import sensory_bridge as sb


class TestM493144SensoryDaemon(unittest.TestCase):
    def test_01_fallback_to_subprocess_when_daemon_fails(self):
        """常驻不可用 ⇒ run() 回退 subprocess.run，仍返回正确 JSON。"""
        _fake = mock.Mock(stdout='{"ok": true, "faces": 1, "cmd": "look"}',
                          stderr="", returncode=0)
        with mock.patch.object(sb, "_daemon_call", return_value=None), \
                mock.patch.object(sb, "enabled", return_value=True), \
                mock.patch.object(sb, "bridge_python",
                                  return_value=sys.executable), \
                mock.patch.object(sb, "_script_path",
                                  return_value=os.path.abspath(__file__)), \
                mock.patch.object(sb.subprocess, "run", return_value=_fake):
            _r = sb.run("look", save=None)
        self.assertTrue(_r.get("ok"), _r)
        self.assertEqual(_r.get("faces"), 1)

    def test_02_daemon_result_preferred(self):
        """常驻可用 ⇒ 直接返回常驻结果（不 spawn）。"""
        with mock.patch.object(sb, "_daemon_call",
                               return_value={"ok": True, "faces": 1,
                                             "transport": "daemon"}), \
                mock.patch.object(sb.subprocess, "run") as _sp:
            _r = sb.run("look")
        self.assertEqual(_r.get("transport"), "daemon")
        self.assertFalse(_sp.called, "常驻成功时不应 spawn")

    def test_03_fail_limit_marks_unavailable_without_raise(self):
        """连续 3 次 HTTP 失败 ⇒ available=False 且不抛异常。"""
        _d = sb._SensoryDaemon()
        _d._proc = object()          # 假装进程在
        _d._port = 1                 # 不可达端口
        _d._fails = 0
        for _ in range(3):
            _r = _d.call("caps", {}, timeout=1.0)
            self.assertIsNone(_r)
        self.assertFalse(_d.available(), f"fails={_d._fails} 应达阈值")
        self.assertGreaterEqual(_d._fails, 3)

    def test_04_disabled_returns_disabled(self):
        with mock.patch.object(sb, "enabled", return_value=False):
            _r = sb.run("look")
        self.assertEqual(_r.get("error"), "disabled")


if __name__ == "__main__":
    unittest.main(verbosity=2)
