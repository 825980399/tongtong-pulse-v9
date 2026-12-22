# -*- coding: utf-8 -*-
"""★493.414 感官桥长文本 speak 超时与重复 spawn 修复单测。

覆盖：
  - 634 字长文本：送 SAPI 实际文本 ≤ 短上限、truncated/original_chars 字段、原文不变；
  - daemon `/speak` 挂起超时：单次短超时内返回 timeout，不二次 spawn；
  - daemon 不可达：按需 spawn 一次且超时有界；
  - 慢 `/speak` 不占 `_SensoryDaemon._lock` 阻塞 caps；
  - daemon 服务端 `/speak` 单飞：并发第二个请求立即 busy，结束后释放；
  - pyttsx3 缺失/init 失败/无 voice 快速失败；PulseMouth `_tts_busy` 复位与日志原因。

全部 fake/monkeypatch/临时目录，不碰真实扬声器、真实 TTS、生产数据/日志。
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc
from nucleus.senses import sensory_bridge as SB


def _load_tools_sb():
    _path = os.path.join(_ROOT, "tools", "senses", "sensory_bridge.py")
    _spec = importlib.util.spec_from_file_location("m493414_tools_sensor_bridge", _path)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


def _load_daemon():
    _path = os.path.join(_ROOT, "tools", "senses", "sensory_bridge_daemon.py")
    _before_path = list(sys.path)
    _had = "sensory_bridge" in sys.modules
    _old = sys.modules.get("sensory_bridge")
    try:
        _spec = importlib.util.spec_from_file_location("m493414_sensor_daemon", _path)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
    finally:
        if _had:
            sys.modules["sensory_bridge"] = _old
        else:
            sys.modules.pop("sensory_bridge", None)
        sys.path[:] = _before_path
    return _mod


def _fake_pyttsx3_module(engine=None, init_exc=None):
    mod = types.ModuleType("pyttsx3")

    def _init(*_a, **_k):
        if init_exc is not None:
            raise init_exc
        return engine

    mod.init = _init
    return mod


class _FakeEngine:
    def __init__(self, voices=("v1",), fail_run=False):
        self.voices = list(voices)
        self.said = []
        self.props = {}
        self._fail_run = fail_run
        self.stopped = 0

    def setProperty(self, key, value):
        self.props[key] = value

    def getProperty(self, key):
        if key == "voices":
            return self.voices
        return None

    def say(self, text):
        self.said.append(text)

    def runAndWait(self):
        if self._fail_run:
            raise RuntimeError("sapi_failed")

    def stop(self):
        self.stopped += 1


class _Srv(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True


def _post_json(port, path, payload, timeout=5.0):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


class TestSpeakTruncate:
    def test_01_tools_cmd_speak_truncates_634_and_keeps_original(self, monkeypatch):
        tsb = _load_tools_sb()
        eng = _FakeEngine()
        monkeypatch.setitem(sys.modules, "pyttsx3", _fake_pyttsx3_module(eng))
        monkeypatch.delenv("SENSORY_BRIDGE_SPEAK_MAX_CHARS", raising=False)
        monkeypatch.delenv("PULSE_SENSORY_BRIDGE_SPEAK_MAX_CHARS", raising=False)
        text = "长" * 634
        r = tsb.cmd_speak(text)
        assert r.get("ok") is True, r
        assert r.get("chars") == 120
        assert r.get("original_chars") == 634
        assert r.get("truncated") is True
        assert len(eng.said) == 1
        assert len(eng.said[0]) == 120
        assert eng.said[0] == "长" * 120
        assert len(text) == 634, "原文不得被改写"

    def test_02_tools_cmd_speak_limit_env_adjustable(self, monkeypatch):
        tsb = _load_tools_sb()
        eng = _FakeEngine()
        monkeypatch.setitem(sys.modules, "pyttsx3", _fake_pyttsx3_module(eng))
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_MAX_CHARS", "32")
        r = tsb.cmd_speak("字" * 80)
        assert r.get("ok") is True, r
        assert r.get("chars") == 32 and r.get("original_chars") == 80
        assert r.get("truncated") is True
        assert len(eng.said[0]) == 32

    def test_03_client_speak_truncates_before_send_and_reports_original(self, monkeypatch):
        captured = {}

        def _fake_run(cmd, timeout=None, **kwargs):
            captured["cmd"] = cmd
            captured["timeout"] = timeout
            captured["text"] = kwargs.get("text")
            _n = len(kwargs.get("text") or "")
            return {"ok": True, "cmd": "speak", "chars": _n, "original_chars": _n,
                    "truncated": False, "ts": 1.0}

        monkeypatch.setattr(SB, "run", _fake_run)
        monkeypatch.delenv("SENSORY_BRIDGE_SPEAK_MAX_CHARS", raising=False)
        monkeypatch.delenv("PULSE_SENSORY_BRIDGE_SPEAK_MAX_CHARS", raising=False)
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "7.5")
        r = SB.speak("长" * 634)
        assert captured["cmd"] == "speak"
        assert captured["timeout"] == pytest.approx(7.5)
        assert len(captured["text"]) == 120
        assert r.get("ok") is True
        assert r.get("truncated") is True
        assert r.get("chars") == 120 and r.get("original_chars") == 634

    def test_04_speak_timeout_and_limit_defaults(self, monkeypatch):
        monkeypatch.delenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", raising=False)
        monkeypatch.delenv("PULSE_SENSORY_BRIDGE_SPEAK_TIMEOUT", raising=False)
        monkeypatch.delenv("SENSORY_BRIDGE_SPEAK_MAX_CHARS", raising=False)
        monkeypatch.delenv("PULSE_SENSORY_BRIDGE_SPEAK_MAX_CHARS", raising=False)
        assert SB._m493414_speak_timeout() == 10.0
        assert SB._m493414_speak_max_chars() == 120


class TestSpeakFastFail:
    def test_10_pyttsx3_missing_returns_fast(self, monkeypatch):
        tsb = _load_tools_sb()
        monkeypatch.setitem(sys.modules, "pyttsx3", None)
        t0 = time.time()
        r = tsb.cmd_speak("你好")
        assert time.time() - t0 < 0.5, "pyttsx3 缺失不得卡住"
        assert r.get("ok") is False, r
        assert r.get("cmd") == "speak"
        assert "ModuleNotFoundError" in str(r.get("error")) or "ImportError" in str(r.get("error"))
        assert r.get("chars") == 2 and r.get("original_chars") == 2
        assert r.get("truncated") is False

    def test_11_init_failure_returns_fast(self, monkeypatch):
        tsb = _load_tools_sb()
        monkeypatch.setitem(sys.modules, "pyttsx3",
                            _fake_pyttsx3_module(init_exc=RuntimeError("init_boom")))
        t0 = time.time()
        r = tsb.cmd_speak("你好")
        assert time.time() - t0 < 0.5, "init 失败不得卡住"
        assert r.get("ok") is False and r.get("cmd") == "speak"
        assert "init_boom" in str(r.get("error"))

    def test_12_no_voice_returns_fast(self, monkeypatch):
        tsb = _load_tools_sb()
        eng = _FakeEngine(voices=())
        monkeypatch.setitem(sys.modules, "pyttsx3", _fake_pyttsx3_module(eng))
        t0 = time.time()
        r = tsb.cmd_speak("你好")
        assert time.time() - t0 < 0.5, "无可用 voice 不得卡住"
        assert r.get("ok") is False and r.get("error") == "no_voice"
        assert r.get("cmd") == "speak"
        assert eng.said == []

    def test_13_client_speak_propagates_timeout(self, monkeypatch):
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.5")
        monkeypatch.setattr(SB, "run", lambda cmd, timeout=None, **kw: {
            "ok": False, "error": "timeout", "cmd": cmd, "seconds": 0.5})
        r = SB.speak("长" * 634)
        assert r.get("ok") is False and r.get("error") == "timeout"
        assert r.get("cmd") == "speak"


class TestDaemonTimeoutNoDoubleSpawn:
    def test_20_daemon_speak_hang_times_out_without_second_spawn(self, monkeypatch):
        class _Hang(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                time.sleep(3.0)
                try:
                    body = b'{"ok": true, "cmd": "speak"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception as _e_log:
                    silent_exc(_e_log, where="test_m493414::hang.do_POST", level="debug")
                    return

        srv = _Srv(("127.0.0.1", 0), _Hang)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        d = SB._SensoryDaemon()
        d._proc = object()
        d._port = int(srv.server_address[1])
        d._fails = 0
        monkeypatch.setattr(SB, "_DAEMON", d)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        monkeypatch.setattr(SB, "bridge_python", lambda: sys.executable)
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.4")
        spawn_calls = []

        def _no_spawn(*args, **kwargs):
            spawn_calls.append(args)
            raise AssertionError("超时后不得二次 spawn")

        monkeypatch.setattr(SB.subprocess, "run", _no_spawn)
        try:
            t0 = time.time()
            r = SB.speak("长" * 634)
            elapsed = time.time() - t0
        finally:
            srv.shutdown()
            srv.server_close()
        assert r.get("ok") is False, r
        assert r.get("error") == "timeout", r
        assert r.get("cmd") == "speak", r
        assert elapsed <= 0.4 + 1.5, f"超时耗时 {elapsed:.2f}s 过长"
        assert len(spawn_calls) == 0, "daemon 请求超时不得回退第二次 speak spawn"
        assert d._fails >= 1

    def test_21_daemon_unavailable_falls_back_single_spawn_bounded(self, monkeypatch):
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.5")
        monkeypatch.setattr(SB, "_daemon_call", lambda *a, **k: None)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        monkeypatch.setattr(SB, "bridge_python", lambda: sys.executable)
        monkeypatch.setattr(SB, "_script_path", lambda: os.path.abspath(__file__))
        seen = {}

        class _CP:
            stdout = json.dumps({"ok": True, "cmd": "speak", "chars": 4,
                                 "original_chars": 4, "truncated": False, "ts": 1.0})
            stderr = ""
            returncode = 0

        def _fake_run(argv, **kwargs):
            seen["argv"] = argv
            seen["timeout"] = kwargs.get("timeout")
            seen["n"] = seen.get("n", 0) + 1
            return _CP()

        monkeypatch.setattr(SB.subprocess, "run", _fake_run)
        r = SB.speak("你好世界")
        assert r.get("ok") is True, r
        assert r.get("chars") == 4 and r.get("original_chars") == 4
        assert r.get("truncated") is False
        assert seen.get("n") == 1, "按需 spawn 只允许一次"
        assert 0.4 <= seen.get("timeout", 0) <= 0.5, seen
        assert "--cmd" in seen.get("argv", []) and "speak" in seen.get("argv", [])

    def test_21b_daemon_dead_port_spawns_once_within_short_budget(self, monkeypatch):
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.4")
        d = SB._SensoryDaemon()
        d._proc = object()
        d._port = 1
        d._fails = 0
        monkeypatch.setattr(SB, "_DAEMON", d)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        monkeypatch.setattr(SB, "bridge_python", lambda: sys.executable)
        monkeypatch.setattr(SB, "_script_path", lambda: os.path.abspath(__file__))
        seen = {}

        class _CP:
            stdout = json.dumps({"ok": True, "cmd": "speak", "chars": 4,
                                 "original_chars": 4, "truncated": False, "ts": 1.0})
            stderr = ""
            returncode = 0

        def _fake_run(argv, **kwargs):
            seen["timeout"] = kwargs.get("timeout")
            seen["n"] = seen.get("n", 0) + 1
            return _CP()

        monkeypatch.setattr(SB.subprocess, "run", _fake_run)
        t0 = time.time()
        r = SB.speak("你好世界")
        elapsed = time.time() - t0
        assert r.get("ok") is True, r
        assert seen.get("n") == 1, "不可达按需 spawn 只允许一次"
        assert 0.1 <= seen.get("timeout", 0) <= 0.4, seen
        assert elapsed <= 0.4 + 1.0, f"最坏墙钟不应超过短超时+余量: {elapsed:.2f}s"

    def test_22_daemon_unreachable_spawn_timeout_single_bounded(self, monkeypatch):
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.3")
        monkeypatch.setattr(SB, "_daemon_call", lambda *a, **k: None)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        monkeypatch.setattr(SB, "bridge_python", lambda: sys.executable)
        monkeypatch.setattr(SB, "_script_path", lambda: os.path.abspath(__file__))
        seen = {}

        def _fake_run(argv, **kwargs):
            seen["timeout"] = kwargs.get("timeout")
            seen["n"] = seen.get("n", 0) + 1
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

        monkeypatch.setattr(SB.subprocess, "run", _fake_run)
        t0 = time.time()
        r = SB.speak("你好")
        elapsed = time.time() - t0
        assert r.get("ok") is False and r.get("error") == "timeout"
        assert r.get("cmd") == "speak"
        assert seen.get("n") == 1, "按需 spawn 只允许一次"
        assert 0.2 <= seen.get("timeout", 0) <= 0.3, seen
        assert elapsed < 1.0, f"spawn 超时耗时应短: {elapsed:.2f}s"
        assert 0.2 <= r.get("timeout", 0) <= 0.3, r

    def test_23_fail_limit_speak_timeout_still_no_second_spawn(self, monkeypatch):
        """★493.414补正 B1：_fails=2 恰达阈值时 speak 请求超时不得先熔断再探测导致二次 spawn。"""
        entered = threading.Event()
        release = threading.Event()
        closed = {"done": False}

        class _HangB1(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                entered.set()
                release.wait(timeout=3.0)
                try:
                    body = b'{"ok": true, "cmd": "speak"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception as _e_log:
                    silent_exc(_e_log, where="test_m493414::b1_hang.do_POST", level="debug")
                    return

        srv = _Srv(("127.0.0.1", 0), _HangB1)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

        def _close_server():
            if closed["done"]:
                return
            closed["done"] = True
            try:
                srv.shutdown()
            except Exception as _e_sd:
                silent_exc(_e_sd, where="test_m493414::b1.shutdown", level="debug")
            try:
                srv.server_close()
            except Exception as _e_sc:
                silent_exc(_e_sc, where="test_m493414::b1.server_close", level="debug")

        class _DelayedProc:
            def __init__(self):
                self.terminate_calls = 0
                self.wait_calls = []
                self.kill_calls = 0

            def terminate(self):
                self.terminate_calls += 1
                _close_server()

            def wait(self, timeout=None):
                self.wait_calls.append(timeout)
                time.sleep(1.5)
                return 0

            def kill(self):
                self.kill_calls += 1

        proc = _DelayedProc()
        d = SB._SensoryDaemon()
        d._proc = proc
        d._port = int(srv.server_address[1])
        d._fails = 2
        monkeypatch.setattr(SB, "_DAEMON", d)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        monkeypatch.setattr(SB, "bridge_python", lambda: sys.executable)
        monkeypatch.setattr(SB, "_script_path", lambda: os.path.abspath(__file__))
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.5")
        spawn_calls = []

        def _no_spawn(*args, **kwargs):
            spawn_calls.append(args)
            raise AssertionError("熔断边界不得二次 spawn speak")

        monkeypatch.setattr(SB.subprocess, "run", _no_spawn)
        try:
            t0 = time.time()
            r = SB.speak("长" * 200)
            elapsed = time.time() - t0
        finally:
            release.set()
            _close_server()
        assert r is not None, "熔断边界不得返回 None"
        assert r.get("ok") is False, r
        assert r.get("error") == "timeout", r
        assert r.get("cmd") == "speak", r
        assert r.get("transport") == "daemon", r
        assert spawn_calls == [], f"熔断边界不得二次 spawn: {spawn_calls}"
        assert d._fails >= 3, d._fails
        assert proc.terminate_calls >= 1, "达到阈值应发生熔断清理 terminate"
        assert d._port == 0 and d._proc is None, "熔断清理应复位端口/进程"
        assert elapsed <= 0.5 + 0.5, f"熔断 wait 不得拖长墙钟: {elapsed:.2f}s"
        assert _wait_until(lambda: bool(proc.wait_calls), timeout=0.5), \
            "异步收尾应调用 wait（不阻塞本次返回）"

    def test_24_fail_limit_dead_port_still_falls_back_once(self, monkeypatch):
        """★493.414补正 B1 反证：_fails=2 且 daemon 端口真不可达，仍允许按需 spawn 一次且有界。"""
        _s = socket.socket()
        _s.bind(("127.0.0.1", 0))
        _dead_port = int(_s.getsockname()[1])
        _s.close()

        class _DelayedProc:
            def __init__(self):
                self.terminate_calls = 0
                self.wait_calls = []
                self.kill_calls = 0

            def terminate(self):
                self.terminate_calls += 1

            def wait(self, timeout=None):
                self.wait_calls.append(timeout)
                time.sleep(1.5)
                return 0

            def kill(self):
                self.kill_calls += 1

        proc = _DelayedProc()
        d = SB._SensoryDaemon()
        d._proc = proc
        d._port = _dead_port
        d._fails = 2
        monkeypatch.setattr(SB, "_DAEMON", d)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        monkeypatch.setattr(SB, "bridge_python", lambda: sys.executable)
        monkeypatch.setattr(SB, "_script_path", lambda: os.path.abspath(__file__))
        monkeypatch.setenv("SENSORY_BRIDGE_SPEAK_TIMEOUT", "0.5")
        seen = {}

        class _CP:
            stdout = json.dumps({"ok": True, "cmd": "speak", "chars": 4,
                                 "original_chars": 4, "truncated": False, "ts": 1.0})
            stderr = ""
            returncode = 0

        def _fake_run(argv, **kwargs):
            seen["timeout"] = kwargs.get("timeout")
            seen["n"] = seen.get("n", 0) + 1
            return _CP()

        monkeypatch.setattr(SB.subprocess, "run", _fake_run)
        t0 = time.time()
        r = SB.speak("你好世界")
        elapsed = time.time() - t0
        assert r.get("ok") is True, r
        assert seen.get("n") == 1, "真不可达仍只允许按需 spawn 一次"
        assert 0.1 <= seen.get("timeout", 0) <= 0.5, seen
        assert elapsed <= 0.5 + 0.8, f"不可达回退墙钟应有界: {elapsed:.2f}s"
        assert d._fails >= 3, d._fails
        assert proc.terminate_calls >= 1, "达到阈值应发生熔断清理"
        assert d._port == 0 and d._proc is None
        assert _wait_until(lambda: bool(proc.wait_calls), timeout=0.5), \
            "异步收尾应调用 wait（不阻塞本次返回）"


class TestConcurrency:
    def test_30_slow_speak_does_not_block_caps(self, monkeypatch):
        entered = threading.Event()
        release = threading.Event()

        class _Slow(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                body = json.dumps({"ok": True, "cmd": "caps"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                entered.set()
                release.wait(timeout=4.0)
                body = json.dumps({"ok": True, "cmd": "speak", "chars": 1,
                                   "original_chars": 1, "truncated": False}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception as _e_log:
                    silent_exc(_e_log, where="test_m493414::slow.do_POST", level="debug")
                    return

        srv = _Srv(("127.0.0.1", 0), _Slow)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        d = SB._SensoryDaemon()
        d._proc = object()
        d._port = int(srv.server_address[1])
        d._fails = 0
        monkeypatch.setattr(SB, "_DAEMON", d)
        monkeypatch.setattr(SB, "enabled", lambda: True)
        speak_res = {}

        def _do_speak():
            speak_res["r"] = SB.run("speak", timeout=3.0, text="x")

        th = threading.Thread(target=_do_speak, daemon=True)
        th.start()
        try:
            assert entered.wait(timeout=2.0), "speak 请求未到达服务端"
            t0 = time.time()
            caps_r = SB.run("caps", timeout=5.0)
            elapsed = time.time() - t0
            assert caps_r.get("ok") is True, caps_r
            assert caps_r.get("transport") == "daemon"
            assert elapsed < 0.8, f"慢 /speak 占住 _lock 阻塞 caps: {elapsed:.2f}s"
            assert th.is_alive(), "caps 返回时 speak 应仍在执行（验证并发）"
        finally:
            release.set()
            th.join(timeout=3.0)
            srv.shutdown()
            srv.server_close()
        assert speak_res.get("r", {}).get("ok") is True, speak_res

    def test_40_daemon_speak_busy_rejects_second_and_releases(self, monkeypatch):
        mod = _load_daemon()
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def _slow_speak(text):
            calls.append(text)
            entered.set()
            release.wait(timeout=4.0)
            return {"ok": True, "cmd": "speak", "chars": len(text),
                    "original_chars": len(text), "truncated": False, "ts": time.time()}

        monkeypatch.setattr(mod._sb, "cmd_speak", _slow_speak)
        srv = _Srv(("127.0.0.1", 0), mod._Handler)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        port = int(srv.server_address[1])
        first = {}

        def _first():
            first["r"] = _post_json(port, "/speak", {"text": "第一句"}, timeout=5.0)

        th = threading.Thread(target=_first, daemon=True)
        th.start()
        try:
            assert entered.wait(timeout=2.0), "首个 /speak 未进入 cmd_speak"
            t0 = time.time()
            r2 = _post_json(port, "/speak", {"text": "第二句"}, timeout=2.0)
            elapsed = time.time() - t0
            assert r2.get("ok") is False, r2
            assert r2.get("error") == "busy" and r2.get("cmd") == "speak", r2
            assert elapsed < 1.0
            assert calls == ["第一句"], "并发第二个 /speak 不得叠加进入 cmd_speak"
        finally:
            release.set()
            th.join(timeout=3.0)
        try:
            assert first.get("r", {}).get("ok") is True, first
            r3 = _post_json(port, "/speak", {"text": "第三句"}, timeout=2.0)
            assert r3.get("ok") is True, "忙碌位应在请求结束后释放"
            assert calls == ["第一句", "第三句"]
        finally:
            srv.shutdown()
            srv.server_close()


def _make_mouth():
    pm_mod = importlib.import_module("organs.motor.PulseMouth")
    m = pm_mod.PulseMouth.__new__(pm_mod.PulseMouth)
    m._tts_enabled = True
    m._tts_cooldown_until = 0.0
    m._tts_lock = threading.Lock()
    m._tts_busy = False
    m._tts_fail_count = 0
    m._tts_max_fails = 5
    m._tts_cooldown_seconds = 30.0
    m._tts_engine = None
    logs = []
    beeps = []
    m._log = lambda level, msg: logs.append((str(level), str(msg)))
    m._play_beep = lambda: beeps.append(1)
    return pm_mod, m, logs, beeps


def _wait_until(pred, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class TestPulseMouthTtsReason:
    def test_50_timeout_resets_busy_and_logs_reason(self, tmp_path, monkeypatch):
        pm_mod, m, logs, beeps = _make_mouth()
        fake_file = tmp_path / "organs" / "motor" / "PulseMouth.py"
        fake_file.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(pm_mod, "__file__", str(fake_file))
        monkeypatch.setattr(SB, "speak", lambda text: {
            "ok": False, "error": "timeout", "cmd": "speak", "seconds": 10.0})
        import nucleus.senses.c_ext_guard as ceg
        monkeypatch.setattr(ceg, "sensory_bridge_enabled", lambda: True)
        long_text = "长" * 634
        m._speak_tts(long_text)
        log_path = tmp_path / "data" / "stream" / "mouth_tts_log.json"
        assert _wait_until(
            lambda: (not m._tts_busy) and log_path.is_file()), "TTS 日志未落盘或 _tts_busy 未复位"
        entries = json.loads(log_path.read_text(encoding="utf-8"))
        assert entries, "TTS 日志为空"
        e = entries[-1]
        assert e.get("status") == "failed"
        assert e.get("reason") == "timeout"
        assert e.get("error") == "timeout"
        assert e.get("text") == long_text[:80], "日志原文前缀不得被截断改写"
        joined = "\n".join(msg for _, msg in logs)
        assert "[493.414]" in joined and "timeout" in joined
        assert len(beeps) == 1

    def test_51_truncated_and_busy_log_reasons(self, tmp_path, monkeypatch):
        pm_mod, m, logs, beeps = _make_mouth()
        fake_file = tmp_path / "organs" / "motor" / "PulseMouth.py"
        fake_file.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(pm_mod, "__file__", str(fake_file))
        monkeypatch.setattr(SB, "speak", lambda text: {
            "ok": True, "cmd": "speak", "chars": 120,
            "original_chars": len(text), "truncated": True})
        m._tts_busy = True
        m._speak_tts("被忽略")
        assert m._tts_busy is True
        assert any(("[493.414]" in msg and "busy" in msg) for _, msg in logs)
        m._tts_busy = False
        long_text = "长" * 634
        m._speak_tts(long_text)
        log_path = tmp_path / "data" / "stream" / "mouth_tts_log.json"
        assert _wait_until(
            lambda: (not m._tts_busy) and log_path.is_file()), "截断 TTS 日志未落盘"
        e = json.loads(log_path.read_text(encoding="utf-8"))[-1]
        assert e.get("status") == "success"
        assert e.get("reason") == "truncated"
        assert e.get("text") == long_text[:80]
        joined = "\n".join(msg for _, msg in logs)
        assert "[493.414]" in joined and ("truncated" in joined or "截断" in joined)
        assert beeps == []
