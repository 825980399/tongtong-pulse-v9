# -*- coding: utf-8 -*-
"""★493.144 刀1/刀2 反向用例：眼睛按需取景接通 + 视觉/听觉状态显性化。"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from organs.senses.PulseEars import PulseEars
from organs.senses.PulseEyes import PulseEyes


class TestM493144EyesEars(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_on_pulse_look_calls_m479_look(self):
        _inst = object.__new__(PulseEyes)
        _inst._m493144_last_look_ok = None
        _seen = {}

        def _fake_look(save=None):
            _seen["save"] = save
            _inst._m493144_last_look_ok = True
            return {"ok": True, "faces": 1, "desc": "画面 640x480"}

        _inst.m479_look = _fake_look
        _r = _inst.on_pulse({"event_type": "device.event",
                             "payload": {"task_type": "look", "save": "x.jpg"}})
        self.assertEqual(_r, {"ok": True, "faces": 1, "desc": "画面 640x480"})
        self.assertEqual(_seen["save"], "x.jpg")
        self.assertTrue(_inst._m493144_last_look_ok)

    def test_02_eyes_get_stats_has_new_fields(self):
        _inst = object.__new__(PulseEyes)
        _inst.organ_name = "眼睛"
        _inst._search_count = 0
        _inst.resonance_engine = None
        _inst.is_running = True
        _inst._stream_running = False
        _inst._m493144_last_look_ok = None
        _inst._m479_bridge_available = lambda: False
        _s = _inst.get_stats()
        self.assertEqual(_s["vision_mode"], "disabled")
        self.assertFalse(_s["bridge_available"])
        self.assertIsNone(_s["last_look_ok"])
        # 旧四字段仍在
        for _k in ("organ", "search_count", "resonance_available", "is_running"):
            self.assertIn(_k, _s)

    # ---------- 刀2 ----------
    def test_03_ears_loop_records_listen_ok(self):
        _inst = object.__new__(PulseEars)
        _inst._voice_running = True
        _inst.is_running = True
        _inst._m49389_bridge_ok = False
        _inst._m49389_bridge_fail_count = 0
        _inst._m49389_bridge_last_error = ""
        _inst._bridge_confirmed = True
        _inst._log = lambda *a, **k: None
        _inst._is_valid_speech = lambda t: True
        _inst._emit_voice_message = lambda t: None
        _inst._m49389_bridge_backoff = lambda n: 1.0

        _calls = {"n": 0}

        def _fake_listen(seconds=5):
            _calls["n"] += 1
            if _calls["n"] > 1:
                _inst._voice_running = False     # 只跑一轮
            return {"ok": True, "text": "你好"}

        # ★493.144 返工3：caps 预检必须 mock 掉 —— 否则真实调桥、caps 失败触发 60s 长退避
        with mock.patch("nucleus.senses.sensory_bridge.caps",
                        return_value={"ok": True}), \
                mock.patch("organs.senses.PulseEars._m477_bridge_enabled",
                           return_value=True), \
                mock.patch("organs.senses.PulseEars._m477_bridge_listen", _fake_listen):
            _inst._bridge_listen_loop()
        self.assertTrue(_inst._m493144_last_listen_ok)
        self.assertEqual(_inst._m493144_last_listen_text_len, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
