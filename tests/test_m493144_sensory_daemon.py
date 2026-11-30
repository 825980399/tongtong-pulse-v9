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


    # ---------- ★493.144 返工：caps 不崩 + KeyboardInterrupt 回退 ----------
    def test_05_caps_does_not_kill_daemon(self):
        """起真 daemon（3.12）连打 /caps 2 次 ⇒ 每次都返回正确 JSON 且进程存活。"""
        import json as _json
        import time as _time
        import urllib.request as _ur
        _py312 = r"D://Program Files//Python312//python.exe"
        if not os.path.isfile(_py312):
            self.skipTest("无 3.12 解释器")
        import subprocess as _sp
        _script = os.path.join(_ROOT, "tools", "senses", "sensory_bridge_daemon.py")
        # ★493.146 刀2：用 with 上下文管理器，退出时自动 close stdout/stderr 管道
        #   （原实现 stderr 从未读、两个管道都未 close ⇒ ResourceWarning）
        with _sp.Popen([_py312, _script], stdout=_sp.PIPE, stderr=_sp.PIPE, text=True,
                       encoding="utf-8", errors="replace",
                       env={**os.environ, "PULSE_SIDECAR_PPID": "0"}) as _p:
            try:
                _hs = _json.loads(_p.stdout.readline().strip())
                _op = _ur.build_opener(_ur.ProxyHandler({}))
                for _i in range(2):
                    with _op.open(f"http://127.0.0.1:{_hs['port']}/caps", timeout=60) as _r:
                        _d = _json.loads(_r.read().decode("utf-8"))
                    self.assertTrue(_d.get("ok"), f"caps#{_i + 1} 失败: {_d}")
                    self.assertIsNone(_p.poll(), f"caps#{_i + 1} 后 daemon 退出了")
                    _time.sleep(0.3)
            finally:
                if _p.poll() is None:
                    _p.terminate()
                    try:
                        _p.wait(timeout=5)
                    except Exception:
                        _p.kill()

    def test_06_keyboard_interrupt_falls_back_without_raise(self):
        """返工2：urllib 抛 KeyboardInterrupt ⇒ call() 返回 None 且不向上抛。"""
        _d = sb._SensoryDaemon()
        _d._proc = object()
        _d._port = 1
        _d._fails = 0
        _boom = mock.MagicMock()
        _boom.open.side_effect = KeyboardInterrupt()
        with mock.patch.object(sb.urllib.request, "build_opener", return_value=_boom):
            _r = _d.call("look", {"save": None}, timeout=1.0)
        self.assertIsNone(_r, "KeyboardInterrupt 时不应返回值")
        self.assertGreaterEqual(_d._fails, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
