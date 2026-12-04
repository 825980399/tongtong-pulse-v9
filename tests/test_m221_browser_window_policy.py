# -*- coding: utf-8 -*-
"""★493.221：有头浏览器窗口治理（不再开窗 / 存活验证 kill / 软计数只告警）。"""
import signal
import subprocess
import threading

import organs.motor.PulseController as pc_mod
from organs.motor.PulseController import PulseController


class _Proc:
    def __init__(self, pid=12345, alive=True):
        self.pid = pid
        self._alive = alive

    def poll(self):
        return None if self._alive else 0


def _ctrl(logs=None):
    c = PulseController.__new__(PulseController)
    c._browser_windows = []
    c._browser_soft_open = 0
    c._last_deep_search_time = 0.0
    c._last_url_open_time = 0.0
    c._url_open_hour_start = 0.0
    c._url_open_hour_count = 0
    c._operation_count = 0
    c._url_open_count = 0
    c._load_level = "normal"
    c._permission_config = {}
    c._check_permission = lambda *a, **k: True
    c.LOGS = logs if logs is not None else []
    c._log = lambda lv, msg, *a: c.LOGS.append(str(msg))
    c._m49395_outbound_allowed = lambda u, ctx, **k: (True, "")
    c._get_config = lambda key, default=None: (True if key == "use_subprocess_browser"
                                               else (3 if key == "max_browser_windows" else default))
    c._resolve_headed_browser = lambda: ("edge", r"C:\fake\msedge.exe", "")
    c._write_audit = lambda *a, **k: None
    c._cleanup_browser_windows = lambda: None
    return c


def test_1_no_new_window_flag(monkeypatch):
    c = _ctrl()
    seen = {}

    def _popen(args, **kw):
        seen["args"] = list(args)
        return _Proc(pid=111, alive=True)
    monkeypatch.setattr(subprocess, "Popen", _popen)
    assert c._open_browser_url("https://example.com/a") is True
    assert "--new-window" not in seen["args"]
    assert seen["args"][-1] == "https://example.com/a"


def test_2_search_fallback_no_headed_open(monkeypatch):
    c = _ctrl()
    calls = {"open": 0}
    c._open_browser_url = lambda u: calls.__setitem__("open", calls["open"] + 1) or True
    c._search_deep_headless = lambda *a, **k: {"status": "headless_failed"}
    c._deep_search_active = True
    c._load_level_lock = threading.Lock()
    c._refine_search_url = lambda u, r, t: u
    c._fetch_url_text = lambda u: ""
    c._fallback_single_search = lambda *a, **k: {"status": "fallback"}
    c._get_config = lambda k, d=None: d
    c._cleanup_browser_windows = lambda: None
    r = c._search_deep("https://x.com/s?q=a", "r", "topic", {"search_correlation_id": ""})
    assert r["status"] == "fallback"
    assert calls["open"] == 0
    assert any("[493.221A]" in m for m in c.LOGS), c.LOGS


def test_3_cleanup_kills_only_alive_pids(monkeypatch):
    c = _ctrl()
    c._browser_windows = [101, 202]
    killed = []

    def _kill(pid, sig):
        if pid == 202 and sig == 0:
            raise ProcessLookupError()
        if sig != 0:
            killed.append(pid)
    monkeypatch.setattr(pc_mod.os, "kill", _kill)
    c._cleanup_browser_windows = PulseController._cleanup_browser_windows.__get__(c, PulseController)
    c._cleanup_browser_windows()
    assert killed == [101]
    assert c._browser_windows == []
    assert any("real=1" in m for m in c.LOGS), c.LOGS


def test_4_soft_count_warn_not_kill(monkeypatch):
    c = _ctrl()
    c._browser_soft_open = 3
    killed = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(pid=999, alive=False))
    monkeypatch.setattr(pc_mod.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert c._open_browser_url("https://example.com/b") is True
    assert c._browser_soft_open == 4
    assert killed == []
    assert any("[493.221C]" in m and "soft=4" in m for m in c.LOGS), c.LOGS


def test_5_on_open_url_still_opens():
    c = _ctrl()
    calls = {"n": 0}
    c._open_browser_url = lambda u: calls.__setitem__("n", calls["n"] + 1) or True
    c._load_level_lock = threading.Lock()
    c._load_level = "normal"
    c._last_deep_search_time = 0.0
    c._should_skip_by_cooldown = lambda *a, **k: False
    c._get_config = lambda k, d=None: d
    r = c._on_open_url({"url": "https://example.com/c", "reason": "手动", "deep_search": False})
    assert r.get("status") in ("success", "ok"), r
    assert calls["n"] == 1
