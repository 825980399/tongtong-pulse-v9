# -*- coding: utf-8 -*-
import os, time
from nucleus.semantic.bridge_encoder import BridgeEncoder


def _obj():
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._ready = False; o._attached_pid = 0; o._attached_port = 0
    o._proc = None; o._restarts = 0; o._port = 0
    o._state_reason = ""; o._last_error = ""
    o._handshake_elapsed = 0.0; o._err_tail = lambda: ""
    o._spawn_count = 0; o._attach_count = 0
    o._m346_attach = lambda: (setattr(o, "_attach_count", o._attach_count + 1) or False)
    def _spawn():
        o._spawn_count += 1
        o._ready = True
        return True
    o._spawn = _spawn
    return o


def test_cold_spawn_once():
    o = _obj()
    assert o._ensure() is True and o._spawn_count == 1


def test_attached_dead_pid_recovers():
    o = _obj(); o._ready = True; o._attached_pid = 99999999; o._attached_port = 1
    assert o._ensure() is True
    assert o._spawn_count == 1 and o._attached_pid == 0


def test_attached_alive_no_spawn():
    o = _obj(); o._ready = True; o._attached_pid = os.getpid(); o._attached_port = 1
    assert o._ensure() is True and o._spawn_count == 0


def test_port_file_ttl(tmp_path):
    o = BridgeEncoder.__new__(BridgeEncoder)
    p = tmp_path / "port.json"; p.write_text('{"pid":1,"port":2}')
    old = time.time() - 300; os.utime(p, (old, old))
    o._port_file = str(p)
    assert o._read_port_file() is None
