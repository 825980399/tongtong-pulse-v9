# -*- coding: utf-8 -*-
import json, os, subprocess, sys, threading, time
import pytest
from organs.body import PulseHeart
from organs.brain.PulseCortex import PulseCortex
from nucleus.observation import output_quality as oq


def test_a68_boot_ts_not_inherited(tmp_path):
    p = tmp_path / "alive.json"
    p.write_text(json.dumps({"boot_ts": time.time() - 3 * 86400, "pid": 1}), encoding="utf-8")
    old = PulseHeart._ALIVE_PATH_OVERRIDE
    PulseHeart._ALIVE_PATH_OVERRIDE = str(p)
    try:
        h = PulseHeart.PulseHeart.__new__(PulseHeart.PulseHeart)
        h._m340_write_alive()
        d = json.loads(p.read_text(encoding="utf-8"))
        import psutil
        assert abs(d["boot_ts"] - psutil.Process(os.getpid()).create_time()) < 2
        assert d["boot_ts_source"] in ("psutil", "fallback")
        assert d["boot_ts"] > time.time() - 3 * 86400
    finally:
        PulseHeart._ALIVE_PATH_OVERRIDE = old


def test_a67_faulthandler_real_segfault(tmp_path):
    script = tmp_path / "boom.py"
    log = tmp_path / "fh.log"
    script.write_text(
        "import faulthandler, ctypes\n"
        "f=open(r'%s','w',buffering=1)\n"
        "faulthandler.enable(file=f, all_threads=True)\n"
        "f.write('before\\n'); f.flush()\n"
        "ctypes.string_at(0)\n" % log, encoding="utf-8")
    r = subprocess.run([r"D:/Program Files/Python312/python.exe", str(script)],
                       capture_output=True, text=True, timeout=30)
    txt = log.read_text(encoding="utf-8", errors="ignore")
    assert r.returncode != 0 and ("Fatal Python error" in txt or "Current thread" in txt)


def test_a67_heartbeat_watchdog(tmp_path):
    script = tmp_path / "hb.py"
    log = tmp_path / "hb.log"
    script.write_text(
        "import time\n"
        "from nucleus.faulthandler_watch import enable\n"
        "enable(r'%s', heartbeat_sec=2)\n"
        "time.sleep(5)\n" % log, encoding="utf-8")
    _env = dict(os.environ)
    _env["PYTHONPATH"] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    subprocess.run([r"D:/Program Files/Python312/python.exe", str(script)],
                   timeout=30, env=_env)
    txt = log.read_text(encoding="utf-8", errors="ignore")
    assert "[A67] faulthandler 已启用" in txt and "心跳>2s 未动" in txt


def test_a86_cid_mismatch_does_not_use_old(monkeypatch):
    import config as cfg
    monkeypatch.setattr(cfg, "CONVERSATION_POOL_DRY_RUN", False)
    oq.clear(); oq.record("old", 0.95, "old")
    c = PulseCortex.__new__(PulseCortex)
    c._m345_dialog_ctx = {"new": {"question": "请说明一下胃消化食物的具体过程",
                                  "user_name": "小林", "ts": time.time()}}
    c._m345_ledgered = {}; c._m345_lock = threading.Lock(); rows = []
    c._log = lambda *a, **k: rows.append(str(a[-1]))
    c._log_ignored_exception = lambda *a, **k: None
    calls = []
    class IW:
        def _record_conversation(self, *a, **k): calls.append(a)
    c.inner_world = IW()
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "new",
                           "confidence": 0.9,
                           "content": "今天天气不错，适合出门散步。"}, {})
    assert calls == [] and any("[493.344][入池闸]" in x for x in rows)


def test_a86_same_cid_uses_own_rel(monkeypatch):
    import config as cfg
    monkeypatch.setattr(cfg, "CONVERSATION_POOL_DRY_RUN", False)
    oq.clear(); oq.record("new", 0.9, "ok")
    c = PulseCortex.__new__(PulseCortex)
    c._m345_dialog_ctx = {"new": {"question": "你的胃怎么消化",
                                  "user_name": "小林", "ts": time.time()}}
    c._m345_ledgered = {}; c._m345_lock = threading.Lock()
    c._log = lambda *a, **k: None; c._log_ignored_exception = lambda *a, **k: None
    calls = []
    class IW:
        def _record_conversation(self, *a, **k): calls.append(a)
    c.inner_world = IW()
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "new",
                           "confidence": 0.9,
                           "content": "胃通过胃酸和蠕动消化食物。"}, {})
    assert len(calls) == 1
