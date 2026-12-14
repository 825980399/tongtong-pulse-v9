# -*- coding: utf-8 -*-
import json, os
from nucleus.semantic.bridge_encoder import BridgeEncoder, _EXPECT_DIM


class _Resp:
    def __init__(self, d): self._b = json.dumps(d).encode()
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_attach_good(monkeypatch):
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = "x"; o._ready = False; o._port = 0
    o._read_port_file = lambda: {"pid": os.getpid(), "port": 5123, "ready": True}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp(
        {"dim": _EXPECT_DIM, "model": "BAAI/bge-small-zh-v1.5"}))
    assert o._m346_attach() is True and o._ready is True and o._port == 5123


def test_attach_dim_mismatch(monkeypatch):
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = "x"; o._ready = False; o._port = 0
    o._read_port_file = lambda: {"pid": os.getpid(), "port": 5123, "ready": True}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp(
        {"dim": _EXPECT_DIM + 1, "model": "bge"}))
    assert o._m346_attach() is False


def test_attach_dead_pid(monkeypatch):
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = "x"; o._ready = False; o._port = 0
    o._read_port_file = lambda: {"pid": 99999999, "port": 5123, "ready": True}
    assert o._m346_attach() is False


def test_recursion_guard(monkeypatch):
    monkeypatch.setenv("PULSE_IN_SIDECAR", "1")
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._last_error = ""; o._state_reason = ""
    assert o._spawn() is False and "禁递归" in o._state_reason


def test_attach_bad_model(monkeypatch):
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = "x"; o._ready = False; o._port = 0
    o._read_port_file = lambda: {"pid": os.getpid(), "port": 5123, "ready": True}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp(
        {"dim": _EXPECT_DIM, "model": "other-model"}))
    assert o._m346_attach() is False


def test_child_env_sets_in_sidecar():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "nucleus/semantic/bridge_encoder.py"), encoding="utf-8").read()
    assert '_env["PULSE_IN_SIDECAR"] = "1"' in src
