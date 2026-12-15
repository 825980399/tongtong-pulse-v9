# -*- coding: utf-8 -*-
import os, threading, time
import pytest
from organs.brain.pulse_inner_world_support import PulseInnerWorldSupportMixin as M
from nucleus.semantic.bridge_encoder import BridgeEncoder


def _sup(handler=None):
    o = M.__new__(M)
    o._inference_count = 0
    o._log = lambda *a, **k: None
    o._QICA_METHOD_HANDLERS = {"health_check": "_h"}
    o._h = handler or (lambda q: "这是一段足够长的真实健康检查报告内容用于确认采纳后立即发出回答。")
    em = []
    o._emit = lambda et, payload, **kw: em.append((et, payload))
    o._m351_active_cid = ""
    return o, em


def test_j1_single_cid():
    o, em = _sup(); o._m351_active_cid = "A"
    o._execute_qica_method("health_check", "当前状态如何", cid="A")
    assert len(em) == 1 and em[0][1]["correlation_id"] == "A"


def test_j2_j3_two_real_threads_guard():
    em = []
    def h(q):
        if "A" in q:
            time.sleep(2.0)
        return ("回答A：" if "A" in q else "回答B：") + "这是一段足够长的真实报告内容用于确认采纳。"
    o, _ = _sup(h)
    o._emit = lambda et, payload, **kw: em.append(payload)
    def work(cid, q):
        o._m351_active_cid = cid
        o._execute_qica_method("health_check", q, cid=cid)
    t1 = threading.Thread(target=work, args=("A", "问题A状态"))
    t2 = threading.Thread(target=work, args=("B", "问题B状态"))
    t1.start(); time.sleep(0.2); t2.start(); t1.join(); t2.join()
    assert len(em) == 1
    assert em[0]["correlation_id"] == "B" and em[0]["content"].startswith("回答B")


def test_j4_no_adopt_no_emit():
    o, em = _sup(lambda q: "短")
    o._m351_active_cid = "A"
    o._execute_qica_method("health_check", "状态", cid="A")
    assert em == []


def test_j6_lock_timeout_no_spawn(tmp_path, monkeypatch):
    pf = tmp_path / "port.json"; lock = tmp_path / "spawn.lock"
    lock.write_text("40000")
    monkeypatch.setenv("PULSE_SIDECAR_LOCK_TIMEOUT", "0.3")
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = str(pf); o._ready = False; o._attached_pid = 0
    o._proc = None; o._restarts = 0; o._state_reason = ""
    o._m346_attach = lambda: False
    spawned = []
    o._spawn = lambda: (spawned.append(1) or True)
    assert o._ensure() is False and spawned == []
    assert o._state_reason == "spawn_lock_timeout"


def test_j7_exception_releases_lock(tmp_path, monkeypatch):
    pf = tmp_path / "port.json"
    monkeypatch.setenv("PULSE_SIDECAR_LOCK_TIMEOUT", "1")
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._port_file = str(pf); o._ready = False; o._attached_pid = 0
    o._proc = None; o._restarts = 0; o._state_reason = ""
    o._m346_attach = lambda: False
    o._spawn = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        o._ensure()
    assert not (tmp_path / "spawn.lock").exists()


def test_j12_a95_full_construction(tmp_path, monkeypatch):
    p = tmp_path / "personas.json"
    monkeypatch.setenv("PULSE_PERSONA_PATH", str(p))
    monkeypatch.setenv("PULSE_PERSONA_ALLOW_TEST_WRITE", "1")
    from organs.identity.PulseSelfAwareness import PulseSelfAwareness
    o = PulseSelfAwareness()
    assert p.is_file()
    import json
    d = json.loads(p.read_text(encoding="utf-8"))
    assert {"小林", "路灯", "<CREATOR_DAUGHTER>", "星轨"} <= set(d)
    assert o._personas["星轨"]["relationship_type"] == "partner"
    r = o._on_record_interaction({"user_name": "星轨", "content": "今天讨论了接口设计",
                                  "depth": "normal", "interaction_type": "conversation"})
    assert o._personas["星轨"]["relationship_type"] == "partner"
