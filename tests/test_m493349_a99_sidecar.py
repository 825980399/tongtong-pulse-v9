# -*- coding: utf-8 -*-
import importlib.util, json, os, time
import pytest
import config as _cfg
from nucleus.semantic.bridge_encoder import BridgeEncoder, _EXPECT_DIM

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("enc_sidecar", os.path.join(ROOT, "tools/semantic/encoder_sidecar.py"))
sc = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(sc)


def test_a99a_release_removes_file(tmp_path, monkeypatch):
    f = tmp_path / "port.json"
    f.write_text(json.dumps({"pid": os.getpid(), "port": 1}), encoding="utf-8")
    monkeypatch.setattr(sc, "_PORT_FILE", str(f))
    sc._release_port_file(os.getpid())
    assert not f.exists()


def test_a99c_ttl_removed_reads_old_file(tmp_path):
    o = BridgeEncoder.__new__(BridgeEncoder)
    f = tmp_path / "port.json"
    f.write_text(json.dumps({"pid": os.getpid(), "port": 1, "ready": True}), encoding="utf-8")
    old = time.time() - 600; os.utime(f, (old, old))
    o._port_file = str(f)
    d = o._read_port_file()
    assert d is not None and d["pid"] == os.getpid()


def test_a99b_dead_then_spawn():
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._ready = False; o._attached_pid = 0; o._proc = None; o._restarts = 0; o._port = 0
    o._read_port_file = lambda: {"pid": 99999999, "port": 1, "ready": False, "ok": False}
    o._spawn = lambda: True
    o._handshake_elapsed = 0.0; o._err_tail = lambda: ""
    assert o._m346_attach() is False


def test_a99d_non_main_no_spawn(monkeypatch):
    monkeypatch.delenv("PULSE_MAIN_PROCESS", raising=False)
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._last_error = ""; o._state_reason = ""
    assert o._spawn() is False
    assert "PULSE_MAIN_PROCESS" in o._state_reason


def test_a99b_ready_false_pid_alive_false():
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._read_port_file = lambda: {"pid": os.getpid(), "port": 1, "ready": False}
    assert o._m346_attach() is False
