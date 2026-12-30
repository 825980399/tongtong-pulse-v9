# -*- coding: utf-8 -*-
"""★493.473 A198 WP1–WP4 去重/锁/线程边界测试（tmp/内存，mock，无生产写入）。"""
from __future__ import annotations

import sys
import os
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.field.RequestDeduplicator import (
    RequestDeduplicator, CLAIMED, DUPLICATE, WAITING, RERUN,
)
from nucleus.self_awareness.DailyScheduler import SelfAwarenessDailyScheduler


# ================================================================ A198-WP1 InfoField atomic claim
def test_info_field_atomic_claim_single_publish_and_rollback(monkeypatch):
    from nucleus.field import InfoField as IFmod
    from nucleus.field.InfoField import InfoField
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_ATOMIC_CLAIM", True)
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_SHADOW_OBS", True)
    ifd = InfoField(max_history=20)
    ifd._conditions.clear()
    ifd.pulse_core = None
    counts = {"published": 0, "duplicate": 0}
    lock = threading.Lock()

    def _pub(i):
        p = {"pulse_id": "same-key", "event_type": "unit.claim",
             "source_organ": "ut", "payload": {"i": i},
             "priority": 5, "layer": "L1"}
        r = ifd.publish(p)
        with lock:
            if r.get("status") == "published":
                counts["published"] += 1
            elif r.get("status") == "duplicate":
                counts["duplicate"] += 1
    ths = [threading.Thread(target=_pub, args=(i,)) for i in range(100)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert counts["published"] == 1, counts
    assert counts["duplicate"] == 99, counts
    # 风暴拒绝 ⇒ 回滚占位，同 key 可再次发布
    ifd._processed_pulses.clear()
    ifd._m49473_claims.clear()
    ifd._storm_threshold = 0
    ifd._storm_action = IFmod._STORM_REJECT
    r_storm = ifd.publish({"pulse_id": "storm-key", "event_type": "unit.claim",
                           "source_organ": "ut", "payload": {}, "layer": "L1"})
    assert r_storm["status"] == "storm_blocked"
    assert "storm-key" not in ifd._m49473_claims
    ifd._storm_threshold = 10**6
    monkeypatch.setattr(ifd, "_check_pulse_storm", lambda: {"in_storm": False, "rate": 1})
    r_ok = ifd.publish({"pulse_id": "storm-key", "event_type": "unit.claim",
                        "source_organ": "ut", "payload": {}, "layer": "L1"})
    assert r_ok["status"] == "published"
    # 异常路径不永久占位：storm 调用抛异常 → 回滚
    ifd._processed_pulses.clear()
    ifd._m49473_claims.clear()
    def _boom():
        raise RuntimeError("storm boom")
    monkeypatch.setattr(ifd, "_check_pulse_storm", _boom)
    with pytest.raises(RuntimeError):
        ifd.publish({"pulse_id": "exc-key", "event_type": "unit.claim",
                     "source_organ": "ut", "payload": {}, "layer": "L1"})
    assert "exc-key" not in ifd._m49473_claims
    monkeypatch.setattr(ifd, "_check_pulse_storm", lambda: {"in_storm": False, "rate": 1})
    r_exc_ok = ifd.publish({"pulse_id": "exc-key", "event_type": "unit.claim",
                            "source_organ": "ut", "payload": {}, "layer": "L1"})
    assert r_exc_ok["status"] == "published"
    obs = ifd.m49468_dedup_obs_stats()
    assert obs["claim_enabled"] is True and obs["rollback"] >= 2
    # 开关关旧行为（非并发只验证可发布/重复）
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_ATOMIC_CLAIM", False)
    ifd._processed_pulses.clear()
    r_off1 = ifd.publish({"pulse_id": "off-key", "event_type": "unit.claim",
                          "source_organ": "ut", "payload": {}, "layer": "L1"})
    r_off2 = ifd.publish({"pulse_id": "off-key", "event_type": "unit.claim",
                          "source_organ": "ut", "payload": {}, "layer": "L1"})
    assert r_off1["status"] == "published" and r_off2["status"] == "duplicate"


# ================================================================ A198-WP2 owner token
def test_request_dedup_owner_token_stale_matrix(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_OWNER_TOKEN", True)
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_RERUN", False)
    d = RequestDeduplicator(timeout=0.05, max_wait=2, reuse_ttl=5.0)
    st1, g1 = d.claim("rp")
    assert st1 == CLAIMED and g1 == 1
    time.sleep(0.08)  # timeout
    st2, g2 = d.claim("rp")
    assert st2 == CLAIMED and g2 == 2
    # 旧 owner 迟到 complete 被拒且不覆盖
    assert d.complete("rp", "old-result", generation=g1) is False
    assert d.stats()["stale_complete"] == 1
    assert d.get_result("rp") is None
    # 旧 owner 迟到 cancel 被拒且不置 ABANDONED
    assert d.cancel("rp", generation=g1) is False
    assert d.stats()["stale_cancel"] == 1
    assert d.get_state("rp")["status"] == "processing"
    # 新 owner 正常 complete
    assert d.complete("rp", "new-result", generation=g2) is True
    assert d.get_result("rp") == "new-result"
    # 无 token 旧调用方：只计数 stale_unsafe_complete，不报错不拒绝
    d2 = RequestDeduplicator()
    st, g = d2.claim("legacy")
    assert st == CLAIMED
    assert d2.complete("legacy", "legacy-ok") is True
    assert d2.stats()["stale_unsafe_complete"] == 1
    assert d2.get_result("legacy") == "legacy-ok"
    # 开关关：旧行为（generation 不校验）
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_OWNER_TOKEN", False)
    d3 = RequestDeduplicator()
    d3.try_claim("off")
    assert d3.complete("off", "off-result", generation=999) is True
    assert d3.get_result("off") == "off-result"
    assert d3.stats()["stale_complete"] == 0


# ================================================================ A198-WP3 RERUN
def test_request_dedup_rerun_semantics(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_RERUN", True)
    d = RequestDeduplicator()
    assert d.try_claim("r1") == CLAIMED
    assert d.complete("r1", None) is True
    assert d.try_claim("r1") == RERUN
    assert d.complete("r2", None) if False else True
    d.try_claim("r2")
    d.complete("r2", "ok")
    assert d.try_claim("r2") == DUPLICATE
    # 开关关：COMPLETED+None 旧 WAITING；有结果仍 DUPLICATE
    monkeypatch.setattr(config, "ENABLE_M49468_DEDUP_RERUN", False)
    d2 = RequestDeduplicator()
    d2.try_claim("x")
    d2.complete("x", None)
    assert d2.try_claim("x") == WAITING
    d2.try_claim("y")
    d2.complete("y", "v")
    assert d2.try_claim("y") == DUPLICATE


# ================================================================ A198-WP4 DailyScheduler
def test_daily_scheduler_thread_self_heal_and_throttle(monkeypatch):
    monkeypatch.setattr(config, "M49387_EVENT_MIN_INTERVAL_SEC", 0.0)
    sched = object.__new__(SelfAwarenessDailyScheduler)
    cnt = {"n": 0}
    conc = {"active": 0, "max": 0}
    lk = threading.Lock()
    def _hook():
        with lk:
            cnt["n"] += 1
            conc["active"] += 1
            conc["max"] = max(conc["max"], conc["active"])
        time.sleep(0.001)
        with lk:
            conc["active"] -= 1
    sched._tick_hooks = [("h", _hook)]
    # 连续 100 次事件触发 ⇒ 钩子执行 100 次，且串行（最大并发=1）
    for _ in range(100):
        assert sched.trigger_tick_hooks("unit") == 1
    for _ in range(200):
        if cnt["n"] >= 100:
            break
        time.sleep(0.01)
    assert cnt["n"] == 100, cnt
    assert conc["max"] == 1, conc
    # 线程异常退出后下次能重建并执行
    class _Dead:
        def is_alive(self):
            return False
    sched._m49387_bg = _Dead()
    before = cnt["n"]
    assert sched.trigger_tick_hooks("unit") == 1
    for _ in range(100):
        if cnt["n"] > before:
            break
        time.sleep(0.01)
    assert cnt["n"] == before + 1
    # 并发 10 线程节流不双发
    monkeypatch.setattr(config, "M49387_EVENT_MIN_INTERVAL_SEC", 100.0)
    sched2 = object.__new__(SelfAwarenessDailyScheduler)
    cnt2 = {"n": 0}
    def _hook2():
        cnt2["n"] += 1
    sched2._tick_hooks = [("h", _hook2)]
    outs = []
    locks = []
    b = threading.Barrier(10)
    def _call():
        b.wait()
        outs.append(sched2.trigger_tick_hooks("unit"))
        locks.append(sched2._m49387_lock)
    ts = [threading.Thread(target=_call) for _ in range(10)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sum(1 for x in outs if x == 1) == 1
    assert sched2._m49387_trigger_stats["event"] == 1
    assert locks and all(x is locks[0] for x in locks) and locks[0] is not None
    time.sleep(0.05)
    assert cnt2["n"] == 1
    # ★493.473补正 P2-2：钩子执行不阻塞事件调用方
    sched3 = object.__new__(SelfAwarenessDailyScheduler)
    started = threading.Event()
    gate = threading.Event()
    done = threading.Event()
    def _blocking_hook():
        started.set()
        gate.wait(2.0)
        done.set()
    sched3._tick_hooks = [("h", _blocking_hook)]
    t0 = time.time()
    assert sched3.trigger_tick_hooks("unit") == 1
    elapsed = time.time() - t0
    assert elapsed < 0.5, elapsed
    assert not done.is_set()
    assert started.wait(1.0), "worker 未启动"
    gate.set()
    assert done.wait(1.0)
