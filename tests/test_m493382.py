# -*- coding: utf-8 -*-
import contextlib, os, sys, threading, time
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import config
from organs.body.PulseLung import PulseLung
from nucleus.const import MouthEvent, DigestEvent


def _wait(cond, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _mk_lung(monkeypatch, remote_fn, flag=True, deadline=1.0):
    monkeypatch.setattr(config, "A127_ASYNC_SELECT_MODEL", flag, raising=False)
    monkeypatch.setattr(config, "A127_SELECT_DEADLINE_SEC", deadline, raising=False)
    monkeypatch.setattr(config, "REMOTE_API_CONFIG", {
        "enabled": True, "api_key": "test-key",
        "default_model": "deepseek-v4-flash", "advanced_model": "deepseek-flash",
    }, raising=False)
    o = PulseLung()
    box = {"emits": [], "logs": [], "feedback": [], "calls": []}
    o._emit = lambda et, payload=None, **kw: box["emits"].append((et, payload or {}, kw))
    o._log = lambda lvl, msg, *a, **k: box["logs"].append(str(msg))
    def _remote(prompt, model="", **kw):
        box["calls"].append((threading.get_ident(), prompt, model))
        return remote_fn(prompt, model, kw)
    o._call_remote_api = _remote
    o._assess_remote_reply_quality = lambda reply, prompt: {
        "passed": True, "level": "high", "score": 4, "issues": []}
    o._feedback_quality_result = lambda **kw: box["feedback"].append(kw)
    o._get_local_models = lambda: []
    o._request_dedup = lambda: None
    o._m65_digest_adaptive_enabled = lambda: False
    o._m65_get_load_level = lambda: "light"
    return o, box


def _close(o):
    st = getattr(o, "_A127_SELECT_STATE", {}) or {}
    for e in list(st.values()):
        t = e.get("timer")
        if t is not None:
            with contextlib.suppress(Exception):
                t.cancel()
    ex = getattr(o, "_a127_executor", None)
    if ex is not None:
        # 先等在途任务/队列排空，再 shutdown（async_ops 的 None 哨兵在满队列时可能放不进）
        _wait(lambda: ex._q.qsize() == 0 and not ex._pending, 2.0)
        ex.shutdown()


def test_defaults_and_flag_off_sync(monkeypatch):
    monkeypatch.setattr(config, "A127_ASYNC_SELECT_MODEL", False, raising=False)
    monkeypatch.setattr(config, "A127_SELECT_DEADLINE_SEC", 55, raising=False)
    assert config.A127_ASYNC_SELECT_MODEL is False and config.A127_SELECT_DEADLINE_SEC == 55
    main_id = threading.get_ident()
    def remote(prompt, model, kw):
        time.sleep(0.15)
        return "胃通过胃酸和胃蛋白酶分解食物，并把食糜送入小肠吸收。"
    o, box = _mk_lung(monkeypatch, remote, flag=False)
    try:
        t0 = time.time()
        r = o._on_select_model({"prompt": "你的胃是怎样消化食物的？", "user_name": "小林",
                                "correlation_id": "cid_382_sync", "is_dialogue": True})
        dt = time.time() - t0
        assert dt >= 0.15 and r.get("status") == "replied"
        assert box["calls"] and box["calls"][0][0] == main_id
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 1
        assert len(box["feedback"]) == 1
        assert not (getattr(o, "_A127_SELECT_STATE", {}) or {})
    finally:
        _close(o)


def test_flag_on_normal_async_fast_return_and_publish(monkeypatch):
    def remote(prompt, model, kw):
        time.sleep(0.25)
        return "胃负责消化，通过胃酸与胃蛋白酶分解食物，形成食糜后进入小肠。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=1.0)
    try:
        t0 = time.time()
        r = o._on_select_model({"prompt": "你的胃是怎样消化食物的？", "user_name": "小林",
                                "correlation_id": "cid_382_normal", "is_dialogue": True})
        dt = time.time() - t0
        assert dt < 0.1 and r.get("status") == "accepted_async" and r.get("correlation_id") == "cid_382_normal"
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 0
        assert _wait(lambda: any(et == MouthEvent.SPEAK for et, _, _ in box["emits"]), 3.0)
        time.sleep(0.1)
        speaks = [p for et, p, _ in box["emits"] if et == MouthEvent.SPEAK]
        assert len(speaks) == 1 and "胃酸" in speaks[0].get("content", "")
        assert len(box["feedback"]) == 1
        assert any(et == DigestEvent.KNOWLEDGE for et, _, _ in box["emits"])
        assert sum(1 for p in o._dialog_history if p.get("role") == "assistant") >= 1
    finally:
        _close(o)


def test_timeout_and_late_drop(monkeypatch):
    def remote(prompt, model, kw):
        time.sleep(0.55)
        return "这是晚到的答案绝不应该第二次输出。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=0.2)
    try:
        r = o._on_select_model({"prompt": "为什么铁在潮湿空气中容易生锈？", "user_name": "小林",
                                "correlation_id": "cid_382_timeout", "is_dialogue": True})
        assert r.get("status") == "accepted_async"
        assert _wait(lambda: any(et == MouthEvent.SPEAK for et, _, _ in box["emits"]), 1.5)
        speaks = [p for et, p, _ in box["emits"] if et == MouthEvent.SPEAK]
        assert len(speaks) == 1 and "晚到" not in speaks[0].get("content", "")
        assert _wait(lambda: any("A127_ASYNC_LATE_DROP" in m for m in box["logs"]), 2.5)
        time.sleep(0.3)
        speaks = [p for et, p, _ in box["emits"] if et == MouthEvent.SPEAK]
        assert len(speaks) == 1
        assert not any(e.get("timer") is not None for e in o._A127_SELECT_STATE.values())
        assert box["feedback"] == []
    finally:
        _close(o)


def test_boundary_quick_done_before_timer(monkeypatch):
    def remote(prompt, model, kw):
        time.sleep(0.05)
        return "铁生锈是铁与氧气和水共同作用生成水合氧化铁。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=0.15)
    try:
        r = o._on_select_model({"prompt": "铁生锈需要哪些条件？", "user_name": "小林",
                                "correlation_id": "cid_382_fast", "is_dialogue": True})
        assert r["status"] == "accepted_async"
        assert _wait(lambda: any(et == MouthEvent.SPEAK for et, _, _ in box["emits"]), 2.0)
        time.sleep(0.25)
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 1
        assert not any("A127_ASYNC_LATE_DROP" in m for m in box["logs"])
        ent = o._A127_SELECT_STATE["cid_382_fast"]
        assert ent["state"] == "done"
    finally:
        _close(o)


def test_same_correlation_id_dedup(monkeypatch):
    def remote(prompt, model, kw):
        time.sleep(0.3)
        return "光合作用是植物把光能转化为化学能并储存在有机物中的过程。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=1.5)
    try:
        p = {"prompt": "植物怎样进行光合作用？", "user_name": "小林",
             "correlation_id": "cid_382_dup", "is_dialogue": True}
        r1 = o._on_select_model(dict(p))
        r2 = o._on_select_model(dict(p))
        assert r1["status"] == "accepted_async" and r2["status"] == "accepted_async"
        assert r2.get("dedup") is True and r2.get("token") == r1.get("token")
        assert len(box["calls"]) == 1
        assert _wait(lambda: any(et == MouthEvent.SPEAK for et, _, _ in box["emits"]), 2.0)
        time.sleep(0.1)
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 1
        assert len(box["calls"]) == 1
        assert list(o._A127_SELECT_STATE.keys()) == ["cid_382_dup"]
    finally:
        _close(o)


def test_queue_full_rejects_no_sync_fallback(monkeypatch):
    def remote(prompt, model, kw):
        time.sleep(0.01)
        return "不应被调用。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=1.0)
    ex = o._m382_get_executor()
    assert ex.max_workers == 2 and ex.max_queue == 8
    release = threading.Event(); started = {"n": 0}; lock = threading.Lock()
    def blocker():
        with lock:
            started["n"] += 1
        release.wait(3.0)
    try:
        for i in range(2):
            ex.submit(f"head-{i}", blocker)
        assert _wait(lambda: started["n"] == 2, 2.0)
        for i in range(8):
            ex.submit(f"block-{i}", blocker)
        assert ex._q.qsize() == 8, ex._q.qsize()
        r = o._on_select_model({"prompt": "请说明一下潮汐形成的物理原因？", "user_name": "小林",
                                "correlation_id": "cid_382_full", "is_dialogue": True})
        assert r["status"] == "rejected" and r["reason"] == "async_queue_full"
        assert box["calls"] == []
        speaks = [p for et, p, _ in box["emits"] if et == MouthEvent.SPEAK]
        assert len(speaks) == 1
        # 后台请求被拒不 SPEAK
        r2 = o._on_select_model({"prompt": "整理一下潮汐相关的知识要点", "user_name": "小林",
                                 "correlation_id": "cid_382_full_bg", "is_dialogue": False,
                                 "is_background_learning": True})
        assert r2["status"] == "rejected"
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 1
        assert any("队列满拒绝" in m for m in box["logs"])
        assert box["calls"] == []
    finally:
        release.set()
        ex_for_close = getattr(o, "_a127_executor", None)
        if ex_for_close is not None:
            _wait(lambda: ex_for_close._q.qsize() == 0 and not ex_for_close._pending, 2.5)
        _close(o)


def test_worker_no_emit_and_tls_and_state_running(monkeypatch):
    gate = threading.Event(); entered = threading.Event(); seen = {}
    def remote(prompt, model, kw):
        entered.set()
        seen["tls"] = o._m49_take_call_source()
        seen["worker_id"] = threading.get_ident()
        gate.wait(3.0)
        return "潮汐主要由月球和太阳的引力作用引起，海水随之周期性涨落。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=1.5)
    try:
        r = o._on_select_model({"prompt": "潮汐现象是怎样形成的？", "user_name": "小林",
                                "correlation_id": "cid_382_worker", "is_dialogue": True})
        assert r["status"] == "accepted_async"
        assert entered.wait(2.0)
        time.sleep(0.05)
        assert box["emits"] == []
        ent = o._A127_SELECT_STATE["cid_382_worker"]
        assert ent["state"] == "running"
        assert seen["worker_id"] != threading.get_ident()
        assert seen["tls"] is False
        gate.set()
        assert _wait(lambda: any(et == MouthEvent.SPEAK for et, _, _ in box["emits"]), 2.0)
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 1
        assert o._A127_SELECT_STATE["cid_382_worker"]["state"] == "done"
    finally:
        gate.set(); _close(o)


def test_independent_executor_shutdown_cleanup(monkeypatch):
    import nucleus.async_ops as AO
    def remote(prompt, model, kw):
        return "这是一段真实的中文回答，用于验证独立线程池与清理。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=1.0)
    AO.reset_default_executor_for_tests()
    try:
        ex = o._m382_get_executor()
        shared = AO.get_default_executor()
        assert ex is not shared
        r = o._on_select_model({"prompt": "为什么天空呈现蓝色？", "user_name": "小林",
                                "correlation_id": "cid_382_pool", "is_dialogue": True})
        assert r["status"] == "accepted_async"
        assert _wait(lambda: any(et == MouthEvent.SPEAK for et, _, _ in box["emits"]), 2.0)
        ex.shutdown()
        # 独立池关闭后 open_url 共享池仍可用
        assert AO.get_default_executor() is shared
        AO.reset_default_executor_for_tests()
        assert _wait(lambda: not any(t.is_alive() and t.name.startswith("A127-Async") for t in threading.enumerate()), 2.0)
    finally:
        _close(o)
        AO.reset_default_executor_for_tests()


def test_background_no_speak_and_tls_true(monkeypatch):
    seen = {}; done = threading.Event()
    def remote(prompt, model, kw):
        seen["tls"] = o._m49_take_call_source()
        seen["id"] = threading.get_ident(); done.set()
        return "光合作用在叶绿体中进行，光反应和暗反应共同完成能量转换。"
    o, box = _mk_lung(monkeypatch, remote, flag=True, deadline=1.0)
    try:
        r = o._on_select_model({"prompt": "整理光合作用的过程要点", "user_name": "小林",
                                "correlation_id": "cid_382_bg", "is_dialogue": False,
                                "is_background_learning": True})
        assert r["status"] == "accepted_async"
        assert done.wait(2.0)
        assert _wait(lambda: o._A127_SELECT_STATE["cid_382_bg"]["state"] == "done", 2.0)
        assert seen["tls"] is True and seen["id"] != threading.get_ident()
        assert sum(1 for et, _, _ in box["emits"] if et == MouthEvent.SPEAK) == 0
    finally:
        _close(o)
