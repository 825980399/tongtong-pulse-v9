# -*- coding: utf-8 -*-
import os, sys, time
import pytest
from nucleus.semantic.bridge_encoder import BridgeEncoder


def _enc(tmp_path):
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = str(tmp_path / "port.json")
    return o


def test_j2_dead_pid_immediate(tmp_path):
    lp = tmp_path / "spawn.lock"; lp.write_text("999999")
    t0 = time.time(); fd = _enc(tmp_path)._m352_lock_acquire(); dt = time.time() - t0
    assert fd is not None and dt < 1.5


def test_j4_garbage_immediate(tmp_path):
    lp = tmp_path / "spawn.lock"; lp.write_text("not-a-pid")
    t0 = time.time(); fd = _enc(tmp_path)._m352_lock_acquire()
    assert fd is not None and time.time() - t0 < 1.5


def test_j3_alive_fresh_timeout_no_remove(tmp_path, monkeypatch):
    lp = tmp_path / "spawn.lock"; lp.write_text(str(os.getpid()))
    monkeypatch.setenv("PULSE_SIDECAR_LOCK_TIMEOUT", "0.4")
    t0 = time.time(); fd = _enc(tmp_path)._m352_lock_acquire()
    assert fd is None and time.time() - t0 >= 0.35 and lp.exists()


def test_j1_real_process_killed_lock_reacquired(tmp_path):
    lp = tmp_path / "spawn.lock"
    ready = tmp_path / "ready.txt"
    script = tmp_path / "holder.py"
    script.write_text(
        "import sys,time,os\nsys.path.insert(0,r'%s')\n"
        "from nucleus.semantic.bridge_encoder import BridgeEncoder\n"
        "o=BridgeEncoder.__new__(BridgeEncoder); o._port_file=r'%s'\n"
        "fd=o._m352_lock_acquire()\n"
        "open(r'%s','w').write(str(os.getpid()))\n"
        "time.sleep(60)\n" % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              str(tmp_path / "port.json"), str(ready)))
    import subprocess, psutil
    p = subprocess.Popen([sys.executable, str(script)])
    for _ in range(100):
        if ready.exists(): break
        time.sleep(0.05)
    assert ready.exists() and lp.exists()
    _pid = int(ready.read_text())
    psutil.Process(_pid).kill()  # 真 kill
    p.wait(timeout=10)
    t0 = time.time(); fd = _enc(tmp_path)._m352_lock_acquire(); dt = time.time() - t0
    assert fd is not None and dt < 3.0
