# -*- coding: utf-8 -*-
import importlib.util, multiprocessing, os, time
import pytest
import config as _cfg
from nucleus.semantic.bridge_encoder import BridgeEncoder

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("enc_sidecar_b", os.path.join(ROOT, "tools/semantic/encoder_sidecar.py"))
sc = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(sc)


def test_watch_parent_disabled_by_default(monkeypatch):
    monkeypatch.setenv("PULSE_SIDECAR_PPID", "99999999")
    monkeypatch.delenv("PULSE_SIDECAR_WATCH_PARENT", raising=False)
    called = []
    monkeypatch.setattr(sc, "_log_exit", lambda *a, **k: called.append(1))
    sc._watch_parent()
    time.sleep(0.05)
    assert called == []


def test_idle_watch_exits(monkeypatch):
    called = []
    _orig_sleep = time.sleep
    monkeypatch.setenv("PULSE_SIDECAR_IDLE_EXIT_SEC", "1")
    monkeypatch.setattr(sc, "_log_exit", lambda *a, **k: called.append("log"))
    monkeypatch.setattr(sc.time, "sleep", lambda s: _orig_sleep(0.01))
    monkeypatch.setattr(sc, "_release_port_file", lambda pid: called.append(pid))
    class Stop(Exception): pass
    monkeypatch.setattr(sc.os, "_exit", lambda c: (_ for _ in ()).throw(Stop()))
    sc._LAST_REQUEST_TS = time.time() - 100
    sc._watch_idle()
    _orig_sleep(0.3)
    assert called, "idle should release port"


def test_touch_request_refreshes():
    old = sc._LAST_REQUEST_TS
    sc._touch_request()
    assert sc._LAST_REQUEST_TS >= old


def _child(info):
    from nucleus.semantic.bridge_encoder import _is_child_process
    info["child"] = _is_child_process()
    info["env"] = os.environ.get("PULSE_MAIN_PROCESS")


def test_real_spawn_child_parent_process():
    mgr = multiprocessing.Manager(); d = mgr.dict()
    ctx = multiprocessing.get_context("spawn")
    p = ctx.Process(target=_child, args=(d,)); p.start(); p.join(20)
    assert p.exitcode == 0 and d.get("child") is True


def test_escape_allows_spawn():
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._last_error = ""; o._state_reason = ""
    o._script = "不存在.py"; o._py = "不存在.exe"; o._err_log = "x.log"
    old = dict(os.environ)
    try:
        os.environ["PULSE_ALLOW_SIDECAR_SPAWN"] = "1"
        os.environ.pop("PULSE_MAIN_PROCESS", None)
        # 不应被 non-main 判据拦截（会走到脚本存在性检查）
        assert o._spawn() is False
        assert "非主进程" not in o._state_reason
    finally:
        os.environ.clear(); os.environ.update(old)


def test_dry_run_still_checks_len_conf(monkeypatch):
    from nucleus.observation import pool_gate as pg
    monkeypatch.setattr(_cfg, "CONVERSATION_POOL_DRY_RUN", True)
    assert pg.should_pool("短", 10, 0.9, 0.5, 0.0, 0.08) is False
    assert pg.should_pool("这是一段足够长的回答内容用于测试", 10, 0.1, 0.5, 0.0, 0.08) is False
    assert pg.should_pool("这是一段足够长的回答内容用于测试", 10, 0.9, 0.5, 0.0, 0.08) is True
