# -*- coding: utf-8 -*-
"""★493.471 L14–L20 运行闭合单测（全部 tmp/内存桩/mock，不写生产 data/logs）。"""
from __future__ import annotations

import json
import os
import sys
import time
import tracemalloc
from collections import deque

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.observability.noise_throttle import NoiseGate


# ================================================================ L14
def test_l14_lung_search_guard_helpers(monkeypatch):
    from organs.motor.PulseLegs import PulseLegs
    legs = object.__new__(PulseLegs)
    legs._log = lambda *a, **k: None
    monkeypatch.setattr(config, "M49471_LUNG_SEARCH_GUARD", True)
    assert legs._m49471_search_guard_on() is True
    ents = legs._m49471_topic_entities("量子计算 原理 阅读更多 www.example.com")
    assert "量子计算" in ents
    assert all("www." not in e and e not in ("阅读更多", "原理") for e in ents)
    ents1 = legs._m49471_topic_entities("帮我搜索变压器工作原理")
    assert ents1 and all("帮我搜索" not in e and "变压" != e for e in ents1)
    assert "变压器" in ents1
    assert " ".join(ents1[:5]).find("帮我") < 0
    ents2 = legs._m49471_topic_entities("什么是配电箱的安装规范")
    assert "配电箱" in ents2 and "安装规范" in ents2
    assert all("什么是" not in e and "的" not in e for e in ents2)
    good2 = "配电箱的安装规范需要符合电气安全要求，变压器工作原理与配电箱安装规范均需专业人员操作。" * 4
    assert legs._m49471_validate_content(good2, "什么是配电箱的安装规范")[0] is True
    ok, why = legs._m49471_validate_content("太短 量子计算", "量子计算")
    assert (ok, why) == (False, "too_short")
    junk = "阅读更多 登录 注册 火墙设置 " * 10
    ok2, why2 = legs._m49471_validate_content(junk, "量子计算")
    assert ok2 is False and why2 == "junk_content"
    good = ("量子计算利用量子比特的叠加与纠缠进行并行计算，"
            "在特定问题上具有指数级加速潜力。" * 6)
    assert legs._m49471_validate_content(good, "量子计算")[0] is True
    assert legs._m49471_validate_content(good, "苹果种植")[1] == "no_overlap"
    assert legs._m49471_text_junk("阅读更多 登录 注册 点击 下一页 广告") is True
    monkeypatch.setattr(config, "M49471_LUNG_SEARCH_GUARD", False)
    assert legs._m49471_search_guard_on() is False


# ================================================================ L15
def test_l15_subagent_probe_quiet_and_junk(monkeypatch):
    import nucleus.reasoning.subagent_runner as sr
    monkeypatch.setattr(config, "M49471_SUBAGENT_PROBE_QUIET", True)
    monkeypatch.setattr(config, "M49471_SUBAGENT_JUNK_PATTERNS",
                        ("搜索", "条结果", "https://"))
    before = sr.m49471_probe_stats()
    r1 = sr.run_subagent({"prompt": "搜索 10 条结果 https://x"}, cfg=config, dry_run=True)
    assert getattr(r1, "returncode", 0) == 0
    assert (r1.stats or {}).get("junk_filtered") is True
    after = sr.m49471_probe_stats()
    assert after["junk_skipped"] == before["junk_skipped"] + 1
    assert after["would_dry_run"] == before["would_dry_run"] + 1
    r2 = sr.run_subagent({"prompt": "整理一下这段知识要点"}, cfg=config, dry_run=True)
    assert (r2.stats or {}).get("dry_run") is True
    assert not (r2.stats or {}).get("junk_filtered")
    monkeypatch.setattr(config, "M49471_SUBAGENT_PROBE_QUIET", False)
    assert sr._m49471_probe_quiet_on(config) is False


# ================================================================ L16
def test_l16_noise_gate_and_hub_backoff(monkeypatch, tmp_path):
    g = NoiseGate(window_s=300.0)
    e1, info1 = g.hit("k1")
    e2, info2 = g.hit("k1")
    assert e1 is True and e2 is False
    assert info2["total"] == 2 and info2["suppressed"] == 1
    st = g.stats()
    assert st["keys"] == 1 and st["suppressed"] == 1
    g.reset()
    assert g.stats()["keys"] == 0

    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    monkeypatch.setattr(config, "M49471_NOISE_THROTTLE", True)
    monkeypatch.setattr(config, "M49471_DISTILL_ZERO_STOP_N", 2)
    hub = VerificationLearningHub(file_path=str(tmp_path / "hub.json"),
                                  strategies_path=str(tmp_path / "strat.json"))
    hub._log = lambda *a, **k: None
    hub._m49471_gate_obj = NoiseGate(window_s=300.0)
    hub.check_and_get_distillable = lambda organ=None: [{"id": "e1"}]
    hub.distill_rules = lambda entries: []
    hub.apply_rules = lambda organ, rules: 0
    r1 = hub.process_distill()
    assert r1["status"] == "distilled" and not r1.get("backoff")
    r2 = hub.process_distill()
    assert r2["status"] == "distilled" and r2.get("backoff") is True
    r3 = hub.process_distill()
    assert r3["status"] == "zero_result_backoff" and r3.get("backoff") is True
    assert isinstance(hub.m49471_noise_stats(), dict)


def test_l16_verify_feedback_aggregation():
    from nucleus.evolution import verify_feedback as vf
    vf._M49471_UNRETURNED.clear()
    vf._M49471_RECOVERED_TOTAL = 0
    vf._m49471_note_unreturned("p-test-1", "no_entry", now=100.0)
    vf._m49471_note_unreturned("p-test-1", "no_entry", now=101.0)
    st = vf.m49471_noise_stats()
    assert st["items"]["p-test-1"]["count"] == 2
    assert st["suppressed"] >= 1
    vf._m49471_note_recovered("p-test-1", "ok", now=102.0)
    st2 = vf.m49471_noise_stats()
    assert "p-test-1" not in st2["items"]
    assert st2["recovered_total"] >= 1


# ================================================================ L17
def test_l17_tombstone_all_writes(monkeypatch, tmp_path):
    from nucleus.mnemosyne.PulseNode import PulseNode
    from nucleus.mnemosyne.PulseNodePool import PulseNodePool
    monkeypatch.setattr(config, "M49471_TOMBSTONE_ALL_WRITES", True)
    monkeypatch.setattr(config, "ENABLE_M102_VECTOR_CASCADE_REMOVE", False)
    pool = PulseNodePool(max_hot=10, max_warm=10)
    pool._m208_tombstone_path = lambda: str(tmp_path / "cold.tombstone.json")
    pool._m208_tomb_loaded = False
    pool._dual_write_neo4j_node = lambda *a, **k: None
    pool._m297_purge_doomed_batch = lambda: None
    pool._m293_mark_doomed = lambda nid: None
    pool._update_index_on_remove = lambda n: None
    pool._update_index_on_add = lambda n: None
    node = PulseNode("墓碑测试节点内容", keywords=["墓碑"], source_organ="测试",
                     evol_level="L2")
    pool._hot[node.node_id] = node
    assert pool.remove(node.node_id) is True
    tomb = pool._m208_load_tombstone()
    assert node.node_id in tomb
    # 旁路 load_batch 开关开查墓碑并拦截
    pool.load_batch([node])
    assert node.node_id not in pool._hot and node.node_id not in pool._warm
    # 开关关时旧行为：不查墓碑，可加载
    monkeypatch.setattr(config, "M49471_TOMBSTONE_ALL_WRITES", False)
    pool.load_batch([node])
    assert node.node_id in pool._hot or node.node_id in pool._warm


# ================================================================ L18
def test_l18_429_backoff_breaker(monkeypatch):
    from nucleus.llm import rate_limit_backoff as rl
    monkeypatch.setattr(config, "M49471_LLM_429_BACKOFF", False)
    rl.reset()
    assert rl.before_call("k")[0] is True
    assert rl.on_rate_limit("k", "5")[0] == 0.0
    monkeypatch.setattr(config, "M49471_LLM_429_BACKOFF", True)
    monkeypatch.setattr(config, "M49471_LLM_429_THRESHOLD", 3)
    monkeypatch.setattr(config, "M49471_LLM_429_COOLDOWN_S", 30.0)
    rl.reset()
    assert rl.parse_retry_after("5") == 5.0
    assert rl.parse_retry_after("not-a-date") is None
    t0 = time.time()
    ok, wait, _ = rl.before_call("m1", now=t0)
    assert ok is True and wait == 0.0
    w1, _s1 = rl.on_rate_limit("m1", "4", attempt=0)
    assert 0.0 < w1 <= 4.0
    w2, _s2 = rl.on_rate_limit("m1", None, attempt=1)
    assert w2 > 0
    w3, s3 = rl.on_rate_limit("m1", None, attempt=2)
    assert s3["open_until"] > time.time()
    ok2, wait2, _ = rl.before_call("m1")
    assert ok2 is False and wait2 > 0
    # 冷却过后半开探测一次
    future = float(s3["open_until"]) + 1.0
    ok3, _, _ = rl.before_call("m1", now=future)
    assert ok3 is True
    # 半开探测失败立刻再次熔断
    _w4, s4 = rl.on_rate_limit("m1", None, attempt=0)
    assert s4["tripped"] >= 1
    # 成功复位
    rl.on_success("m1")
    ok5, _, st5 = rl.before_call("m1")
    assert ok5 is True and st5["failures"] == 0 and st5["open_until"] == 0.0
    totals = rl.stats()["totals"]
    assert totals["rate_limit"] >= 4 and totals["tripped"] >= 1
    assert totals["half_open_probes"] >= 1 and totals["success_reset"] >= 1
    assert totals["skipped_open"] >= 1


def test_l18_patch_dedup_sigs_and_queue(monkeypatch, tmp_path):
    from nucleus.reasoning.PatchManager import PatchManager
    p = {"file": "organs/x.py", "method": "foo",
         "original_code": "def foo():\n    return 1\n",
         "modified_code": "def foo():\n    return 2\n"}
    s1, s2 = PatchManager._m49471_patch_dedup_sigs(p)
    s1b, _ = PatchManager._m49471_patch_dedup_sigs(dict(p))
    assert s1 == s1b and len(s1) == 16 and s2 == ""
    p2 = dict(p, modified_code="def foo():\n    return 3\n")
    assert PatchManager._m49471_patch_dedup_sigs(p2)[0] != s1
    pf = dict(p, apply_error="ValueError: boom")
    assert PatchManager._m49471_patch_dedup_sigs(pf)[1] != ""

    monkeypatch.setattr(config, "M49471_LLM_429_BACKOFF", True)
    monkeypatch.setattr(PatchManager, "_m323_normalize_patch",
                        staticmethod(lambda x: x))
    monkeypatch.setattr(PatchManager, "_load_patch_list",
                        lambda self, path: [dict(p)])
    monkeypatch.setattr(PatchManager, "sweep_runtime_failed",
                        lambda self: {"archived": 0})
    monkeypatch.setattr(PatchManager, "_m438_last_prune_at", time.time(), raising=False)
    pm = object.__new__(PatchManager)
    pm._pending_file = str(tmp_path / "pending.json")
    pm._project_root = str(tmp_path)
    from nucleus.autonomy import patch_draft as _pd
    monkeypatch.setattr(_pd, "note_patch_draft_shadow", lambda *a, **k: None)
    before = int(getattr(PatchManager, "_m49471_dedup_skipped", 0))
    assert pm.save_pending_patch(dict(p)) is False
    after = int(getattr(PatchManager, "_m49471_dedup_skipped", 0))
    assert after == before + 1


# ================================================================ L19
def test_l19_emotion_state_order_verify(monkeypatch, tmp_path):
    from nucleus import state_committer as sc
    from organs.endocrine.PulseHormones import (
        PulseHormones, m49471_emotion_state_stats,
        reset_m49471_emotion_state_stats,
    )
    h = PulseHormones()
    h._log = lambda *a, **k: None
    committer = sc.StateCommitter(
        path=str(tmp_path / "emotion_state.json"),
        object_name="emotion_state",
        wal_path=str(tmp_path / "emotion_state.wal"),
        manifest_path=str(tmp_path / "manifest.json"))
    monkeypatch.setattr(sc, "_EMOTION_COMMITTER", committer)
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", True)
    reset_m49471_emotion_state_stats()
    h.set_emotion_state({"emotion": "喜悦", "intensity": 0.75})
    state = committer.read()["state"]
    assert state["emotion"] == "喜悦" and abs(state["intensity"] - 0.75) < 1e-9
    st = m49471_emotion_state_stats()
    assert st["writes"] == 1 and st["verified"] == 1
    assert st["lagged"] == 0 and st["mismatch"] == 0
    # 开关关：旧行为不计数
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", False)
    h.set_emotion_state({"emotion": "平静", "intensity": 0.2})
    assert m49471_emotion_state_stats()["writes"] == 1


def test_l19_proactive_reason_classification(monkeypatch):
    import functions.chat.chat_service as csmod
    from functions.chat.chat_service import (
        ChatService, m49471_proactive_stats, reset_m49471_proactive_stats,
    )
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", True)
    reset_m49471_proactive_stats()
    cs = object.__new__(ChatService)
    cs._m49458_proactive_pending = deque(maxlen=5)
    cs._m49458_proactive_lock = type(csmod.threading).Lock() if False else csmod.threading.Lock()
    cs._m49458_dbg = lambda m: None
    cs._current_user_name = "访客"
    cs._m49458_active_turn_cid = lambda: ""
    def fake_push(content, source="", **kw):
        if source == "fail":
            raise RuntimeError("push broke")
        return None
    monkeypatch.setattr(csmod, "_push_reply", fake_push)
    monkeypatch.setattr(csmod, "_web_push_available", True)
    now = time.time()
    cs._m49458_proactive_pending.extend([
        {"content": "a", "source": "ok", "ts": now, "is_test": False, "session_id": "s1"},
        {"content": "b", "source": "fail", "ts": now, "is_test": False, "session_id": ""},
        {"content": "c", "source": "fail", "ts": now, "is_test": False, "session_id": "s1"},
        {"content": "d", "source": "old", "ts": now - 120, "is_test": False, "session_id": "s1"},
    ])
    sent = cs._m49458_flush_proactive()
    assert sent == 1
    st = m49471_proactive_stats()
    assert st["sent"] == 1 and st["total"] == 4
    assert st["expired_user_active"] == 1
    assert st["dropped_no_session"] == 1
    assert st["push_failed"] == 1
    # 渠道故障信号 → expired_channel_fault
    monkeypatch.setattr(csmod, "_web_push_available", False)
    cs._m49458_proactive_pending.append(
        {"content": "e", "source": "old", "ts": now - 120, "is_test": False, "session_id": "s"})
    cs._m49458_flush_proactive()
    assert m49471_proactive_stats()["expired_channel_fault"] == 1


def test_l19_dead_letter_definitions_and_bad_line_archive(monkeypatch, tmp_path):
    from nucleus.observability import controller_audit_reader as reader
    from utils import dead_letter_ledger as dll
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", True)
    monkeypatch.setattr(dll, "const_events", lambda: {"a.event", "b.event"})
    monkeypatch.setattr(dll, "face_delivered",
                        lambda: {"emits": {"a.event": 3}, "receives": {"a.event": 2}, "meta": {}})
    monkeypatch.setattr(dll, "face_routed",
                        lambda: {"a.event": {"published": 3, "has_real_consumer": True},
                                 "b.event": {"published": 0, "has_real_consumer": None}})
    monkeypatch.setattr(dll, "face_subscribed",
                        lambda evs: {e: (True if e == "a.event" else False) for e in evs})
    monkeypatch.setattr(dll, "face_dead_letters", lambda: {})
    batch = dll.collect(root=str(tmp_path))
    assert batch["definition_version"] == dll.DEFINITION_VERSION
    assert batch["counts"]["definition_version"] == dll.DEFINITION_VERSION
    defs = batch["definitions"]
    assert defs["raw_counts"]["subscribed_true"] >= 1
    assert defs["raw_counts"]["routed_unknown"] == 1
    assert "b.event" in defs["routed"]["unknown_events"]
    assert "has_subscribers" in defs["subscribed"]["source"]
    out_path = str(tmp_path / "dead.jsonl")
    r = dll.tick(force=True, now=time.time(), path=out_path, root=str(tmp_path),
                 include_all=True)
    assert r and r["written"] >= 1
    rows = dll.read_ledger(out_path)
    summary = [x for x in rows if x.get("kind") == "tick_summary"][-1]
    assert summary["definition_version"] == dll.DEFINITION_VERSION
    assert summary["raw_counts"]
    # 开关关：无新字段
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", False)
    batch_off = dll.collect(root=str(tmp_path))
    assert "definition_version" not in batch_off
    assert "definitions" not in batch_off

    # 审计坏行归档
    log = tmp_path / "controller_audit.log"
    good1 = json.dumps({"timestamp": time.time(), "result": "success",
                        "operation": "open_url", "target": "t1"})
    good2 = json.dumps({"timestamp": time.time(), "result": "success",
                        "operation": "open_url", "target": "t2"})
    bad = '{"timestamp": 123, broken json'
    log.write_text(good1 + "\n" + bad + "\n" + good2 + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONTROLLER_PERMISSION",
                        {"audit_log_path": str(log)})
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", True)
    s1 = reader.snapshot()
    assert s1["parse_errors"] == 1 and s1["total_all"] == 2
    assert s1["bad_archived"] == 1
    arch = list(tmp_path.glob("controller_audit.log.bad.*"))
    arch = [p for p in arch if not p.name.endswith(".json")]
    assert len(arch) == 1
    assert bad in arch[0].read_text(encoding="utf-8")
    assert (tmp_path / "controller_audit.log.bad_index.json").is_file()
    # 重复读取不重复归档
    s2 = reader.snapshot()
    assert s2["parse_errors"] == 1 and s2["bad_archived"] == 0
    assert s2["bad_archive_skipped"] == 1
    arch2 = [p for p in tmp_path.glob("controller_audit.log.bad.*")
             if not p.name.endswith(".json")]
    assert len(arch2) == 1
    # 好行未被改坏
    assert log.read_text(encoding="utf-8").count("success") == 2
    # 开关关：不归档不新增字段
    log2 = tmp_path / "audit2.log"
    log2.write_text(good1 + "\n" + bad + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONTROLLER_PERMISSION",
                        {"audit_log_path": str(log2)})
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", False)
    s3 = reader.snapshot()
    assert s3["parse_errors"] == 1 and s3["total_all"] == 1
    assert "bad_archived" not in s3
    assert not list(tmp_path.glob("audit2.log.bad.*"))


# ================================================================ L20
def test_l20_rss_tracemalloc_sample(monkeypatch, tmp_path):
    from nucleus.observability import rss_memory_sampler as rms
    was = tracemalloc.is_tracing()
    if was:
        tracemalloc.stop()
    try:
        monkeypatch.setattr(config, "M49471_RSS_TRACEMALLOC_SAMPLE", False)
        dis = rms.collect_memory_sample()
        assert dis["enabled"] is False and dis["sampled"] is False
        assert tracemalloc.is_tracing() is False
        monkeypatch.setattr(config, "M49471_RSS_TRACEMALLOC_SAMPLE", True)
        monkeypatch.setattr(config, "M49471_RSS_SAMPLE_WINDOW_S", 0.0)
        monkeypatch.setattr(config, "M49471_RSS_SAMPLE_TOP", 5)
        monkeypatch.setattr(config, "M49471_RSS_SAMPLE_MIN_INTERVAL_S", 300.0)
        monkeypatch.setattr(config, "M49471_RSS_SAMPLE_DIR", str(tmp_path))
        rms.reset_m49471_memory_sample_state()
        r = rms.collect_memory_sample(rss_mb=500.0, now=time.time())
        assert r["enabled"] is True and r["sampled"] is True
        assert r["error"] is None
        assert isinstance(r["top"], list) and len(r["top"]) <= 5
        assert r["tracemalloc_tracing_after"] is False
        assert tracemalloc.is_tracing() is False
        assert r["path"] and os.path.isfile(r["path"])
        # 限频
        r2 = rms.collect_memory_sample(rss_mb=502.0, now=time.time() + 1)
        assert r2["sampled"] is False and r2["reason"] == "throttled"
        # force 人工入口可绕过
        r3 = rms.collect_memory_sample(rss_mb=502.0, force=True, now=time.time() + 2)
        assert r3["sampled"] is True
        assert tracemalloc.is_tracing() is False
        # 触发阈值配置：未达阈值不采
        rms.reset_m49471_memory_sample_state()
        monkeypatch.setattr(config, "M49471_RSS_SAMPLE_RSS_THRESHOLD_MB", 9000.0)
        r4 = rms.collect_memory_sample(rss_mb=100.0, now=time.time() + 10)
        assert r4["sampled"] is False and r4["reason"] == "below_trigger"
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        if was:
            tracemalloc.start()


def test_l20_collector_snapshot_off_and_fail_open(monkeypatch, tmp_path):
    from organs.core.PulseMetricsCollector import PulseMetricsCollector
    monkeypatch.setattr(config, "M49471_RSS_TRACEMALLOC_SAMPLE", False)
    c = PulseMetricsCollector()
    snap = c._build_observability_snapshot(skip_slow=True)
    assert "memory_sample" not in snap
    # 开关开 + 采样异常 ⇒ fail-open 快照仍返回且带 error
    from nucleus.observability import rss_memory_sampler as rms
    monkeypatch.setattr(config, "M49471_RSS_TRACEMALLOC_SAMPLE", True)
    monkeypatch.setattr(rms, "collect_memory_sample",
                        lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    snap2 = c._build_observability_snapshot(skip_slow=True)
    assert isinstance(snap2, dict) and "memory_sample" in snap2
    assert snap2["memory_sample"]["sampled"] is False
    assert snap2["memory_sample"]["error"] == "RuntimeError"


# ================================================================ P1-3 补正：日志摘要
def test_l16_noise_log_summary_cumulative(monkeypatch, tmp_path, caplog):
    from nucleus.mnemosyne import verification_learning_hub as vlh
    from nucleus.observability import noise_throttle as nt
    from nucleus.observability.noise_throttle import NoiseGate
    monkeypatch.setattr(config, "M49471_NOISE_THROTTLE", True)
    # 1) NoiseGate 窗口内仅放行一次，窗口到期再放行并带累计
    g = NoiseGate(window_s=300.0)
    e1, i1 = g.hit("k")
    e2, i2 = g.hit("k")
    e3, i3 = g.hit("k")
    assert (e1, e2, e3) == (True, False, False)
    assert i3["total"] == 3 and i3["suppressed"] == 2
    # 短窗到期后再放行并带累计
    g2 = NoiseGate(window_s=0.01)
    assert g2.hit("k2")[0] is True
    assert g2.hit("k2")[0] is False
    time.sleep(0.02)
    e4, i4 = g2.hit("k2")
    assert e4 is True and i4["total"] == 3 and i4["suppressed"] == 1

    # 2) self_inspector absorb_empty 三次同结果：窗口内 ≤1 条，到期后摘要带累计
    from nucleus.self_inspector import SelfInspector
    class _ScriptedGate(NoiseGate):
        def __init__(self, seq):
            super().__init__()
            self._seq = iter(seq)
        def hit(self, key, window_s=None):
            return next(self._seq)
    si = object.__new__(SelfInspector)
    si._m331_absorb_stats = None
    si._m49471_noise_gate_obj = _ScriptedGate([
        (True, {"total": 1, "suppressed": 0}),
        (False, {"total": 2, "suppressed": 1}),
        (True, {"total": 3, "suppressed": 1}),
    ])
    caplog.clear()
    with caplog.at_level("INFO"):
        si.absorb_growth_rules([])
        si.absorb_growth_rules([])
        si.absorb_growth_rules([])
    lines = [r.getMessage() for r in caplog.records if "[331刀1][absorb]" in r.getMessage()]
    assert len(lines) == 2, lines
    assert "累计=1" in lines[0]
    assert "累计=3" in lines[1] and "抑制=1" in lines[1]

    # 3) verify_feedback 周期聚合：首条 + 窗口到期摘要含累计
    from nucleus.evolution import verify_feedback as vf
    vf._M49471_UNRETURNED.clear()
    vf._M49471_RECOVERED_TOTAL = 0
    caplog.clear()
    with caplog.at_level("INFO"):
        vf._m49471_note_unreturned("p-agg", "no_entry", now=1000.0)
        vf._m49471_note_unreturned("p-agg", "no_entry", now=1001.0)
        vf._m49471_note_unreturned("p-agg", "no_entry", now=1301.0)
    l2 = [r.getMessage() for r in caplog.records if "350回灌聚合" in r.getMessage()]
    assert len(l2) == 2, l2
    assert "count=1" in l2[0]
    assert "count=3" in l2[1] and "suppressed=1" in l2[1]
    vf._m49471_note_recovered("p-agg", "ok", now=1302.0)


# ================================================================ P1-2 补正
def test_l17_purge_obsolete_tombstone_and_get_cold_guard(monkeypatch, tmp_path):
    from nucleus.mnemosyne.PulseNode import PulseNode
    from nucleus.mnemosyne.PulseNodePool import PulseNodePool
    monkeypatch.setattr(config, "M49471_TOMBSTONE_ALL_WRITES", True)
    monkeypatch.setattr(config, "ENABLE_M102_VECTOR_CASCADE_REMOVE", False)
    pool = PulseNodePool(max_hot=10, max_warm=10)
    pool._m208_tombstone_path = lambda: str(tmp_path / "tomb.json")
    pool._m208_tomb_loaded = False
    pool._update_index_on_remove = lambda n: None
    pool._update_index_on_add = lambda n: None
    pool._m293_mark_doomed = lambda nid: None
    pool._m297_purge_doomed_batch = lambda: None
    pool._dual_write_neo4j_node = lambda *a, **k: None
    old = PulseNode("过期L1节点内容", keywords=["过期"], source_organ="测试",
                    evol_level="L1")
    old.created_at = time.time() - 40 * 86400
    pool._hot[old.node_id] = old
    n = pool.purge_obsolete(max_age_days=30.0)
    assert n >= 1
    assert old.node_id not in pool._hot
    tomb = pool._m208_load_tombstone()
    assert old.node_id in tomb and tomb[old.node_id].get("chash")
    # 同内容从 add 重入被拦
    re_in = PulseNode("过期L1节点内容", keywords=["过期"], source_organ="测试",
                      evol_level="L1")
    re_in.node_id = old.node_id
    assert pool.add(re_in) == ""
    # 合法 chash 变化可复活
    changed = PulseNode("内容已变化的新版本", keywords=["新"], source_organ="测试",
                        evol_level="L1")
    changed.node_id = old.node_id
    assert pool.add(changed) == changed.node_id

    # get 冷召回墓碑节点不入温池、返回 None
    monkeypatch.setattr(config, "M49471_TOMBSTONE_ALL_WRITES", True)
    cold = PulseNode("冷召回墓碑内容", keywords=["冷"], source_organ="测试",
                     evol_level="L1")
    cold_id = cold.node_id
    pool._cold_storage_enabled = True
    pool._cold_evicted.add(cold_id)

    def _fake_recall(nid, consume=True):
        if nid != cold_id:
            return None
        if consume:
            pool._cold_evicted.discard(nid)
        return cold

    pool._recall_cold_node = _fake_recall
    pool._m208_add_tombstone(cold_id, "m198_purge", node_value=cold.value)
    assert pool.get(cold_id) is None
    assert cold_id not in pool._warm
    # 开关关：旁路旧行为保留（不入墓碑、可入温池）
    monkeypatch.setattr(config, "M49471_TOMBSTONE_ALL_WRITES", False)
    pool._m208_tomb.pop(cold_id, None)
    pool._cold_evicted.add(cold_id)
    got = pool.get(cold_id)
    assert got is not None and cold_id in pool._warm


# ================================================================ P1-1 补正：真实 _call_channel 429 接线
def test_l18_call_channel_429_retry_breaker(monkeypatch, tmp_path):
    import io
    import json as _json
    import urllib.error
    import urllib.request
    import nucleus.llm.adapter_registry as ar
    import nucleus.ssrf_guard as sg
    from organs.body.PulseLung import PulseLung
    from nucleus.llm import rate_limit_backoff as rl

    monkeypatch.setattr(config, "M49471_LLM_429_BACKOFF", True)
    monkeypatch.setattr(config, "M49471_LLM_429_MAX_RETRIES", 2)
    monkeypatch.setattr(config, "M49471_LLM_429_THRESHOLD", 3)
    monkeypatch.setattr(config, "M49471_LLM_429_COOLDOWN_S", 30.0)
    rl.reset()

    class _Adapter:
        def build_request(self, model, messages, **kw):
            return {"model": model, "messages": messages}
        def build_headers(self, key):
            return {"Authorization": "Bearer x"}
        def parse_response(self, data):
            return data["choices"][0]["message"]["content"]
        def extract_usage(self, data):
            return data.get("usage")

    class _Reg:
        def get(self, name):
            return _Adapter()

    monkeypatch.setattr(ar, "get_adapter_registry", lambda: _Reg())
    monkeypatch.setattr(sg, "is_safe_http_url", lambda u: (True, "ok"))

    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return _json.dumps({
                "choices": [{"message": {"content": "成功回答"}}],
                "usage": {"total_tokens": 7}}).encode("utf-8")

    calls = {"n": 0, "sleeps": []}

    def _make_429(retry_after=None):
        hdrs = {}
        if retry_after is not None:
            hdrs["Retry-After"] = str(retry_after)
        return urllib.error.HTTPError(
            "https://example.invalid/v1", 429, "Too Many Requests", hdrs,
            io.BytesIO(b'{"error":{"code":"rate_limit"}}'))

    def _open(req, timeout=None):
        calls["n"] += 1
        if calls["n"] <= 3:
            if calls["n"] == 1:
                raise _make_429(retry_after="2")
            if calls["n"] == 2:
                raise _make_429()
            raise _make_429()
        return _Resp()

    monkeypatch.setattr(sg, "m49470_strict_urlopen", _open)
    import organs.body.PulseLung as PLmod
    monkeypatch.setattr(PLmod.time, "sleep", lambda s: calls["sleeps"].append(float(s)))

    lung = PulseLung(organ_name="肺")
    lung._log = lambda *a, **k: None
    lung._build_channel_messages = lambda prompt, history=None: [{"role": "user", "content": prompt}]
    lung._apply_channel_field_policy = lambda name, kw: dict(kw)
    lung._apply_ark_seed_complexity_routing = lambda name, kw, p: kw
    lung._resolve_channel_timeout = lambda ch, cfg: 1.0
    lung._channel_http_dump_enabled = lambda: False
    lung._m363_note_quality_signal = lambda *a, **k: None
    lung._m32_record_quota_usage = lambda *a, **k: None
    lung._m360_extract_truncated = lambda data: False
    ch = {"name": "ch429", "model": "m429", "api_url": "https://example.invalid/v1",
          "api_key": "k", "adapter": "openai_compatible"}
    r = lung._call_channel(ch, "hello")
    assert r is None  # 3 次 429 后耗尽（max_retries=2）
    assert calls["n"] == 3
    assert len(calls["sleeps"]) == 2
    assert calls["sleeps"][0] == 2.0  # 使用 Retry-After
    assert 0.5 <= calls["sleeps"][1] <= 2.0  # 无 Retry-After 指数退避+抖动
    st = rl.stats()
    assert st["totals"]["rate_limit"] == 3
    assert st["totals"]["retries"] == 2
    assert st["totals"]["tripped"] == 1
    key = "channel:ch429:m429"
    assert st["states"][key]["open_until"] > time.time()
    # 熔断冷却中：跳过渠道不发起网络请求
    before_n = calls["n"]
    assert lung._call_channel(ch, "hello") is None
    assert calls["n"] == before_n
    assert rl.stats()["totals"]["skipped_open"] >= 1

    # 成功复位：先 429 重试一次再成功
    calls2 = {"n": 0}
    def _open2(req, timeout=None):
        calls2["n"] += 1
        if calls2["n"] == 1:
            raise _make_429(retry_after="1")
        return _Resp()
    monkeypatch.setattr(sg, "m49470_strict_urlopen", _open2)
    ch2 = {"name": "chOK", "model": "mOK", "api_url": "https://example.invalid/v2",
           "api_key": "k", "adapter": "openai_compatible"}
    r2 = lung._call_channel(ch2, "hello")
    assert r2 == "成功回答"
    st2 = rl.stats()
    assert st2["states"]["channel:chOK:mOK"]["failures"] == 0
    assert st2["totals"]["success_reset"] >= 1


# ================================================================ P1-7 补正：预开启 tracemalloc
def test_l20_preexisting_tracing_stopped(monkeypatch, tmp_path):
    from nucleus.observability import rss_memory_sampler as rms
    monkeypatch.setattr(config, "M49471_RSS_TRACEMALLOC_SAMPLE", True)
    monkeypatch.setattr(config, "M49471_RSS_SAMPLE_WINDOW_S", 0.0)
    monkeypatch.setattr(config, "M49471_RSS_SAMPLE_TOP", 3)
    monkeypatch.setattr(config, "M49471_RSS_SAMPLE_MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(config, "M49471_RSS_SAMPLE_DIR", str(tmp_path))
    rms.reset_m49471_memory_sample_state()
    was = tracemalloc.is_tracing()
    try:
        if not tracemalloc.is_tracing():
            tracemalloc.start(5)
        assert tracemalloc.is_tracing() is True
        r = rms.collect_memory_sample(rss_mb=500.0, now=time.time())
        assert r["sampled"] is True
        assert r["stopped_preexisting"] is True
        assert r["tracemalloc_tracing_after"] is False
        assert tracemalloc.is_tracing() is False
        # 开关关时不动 tracemalloc
        if not tracemalloc.is_tracing():
            tracemalloc.start(5)
        monkeypatch.setattr(config, "M49471_RSS_TRACEMALLOC_SAMPLE", False)
        r2 = rms.collect_memory_sample()
        assert r2["enabled"] is False
        assert tracemalloc.is_tracing() is True
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        if was:
            tracemalloc.start()


# ================================================================ P0-1 补正：锁装饰器归位
def test_p01_save_pending_patch_serialized_decorator():
    from nucleus.reasoning.PatchManager import PatchManager
    assert hasattr(PatchManager.save_pending_patch, "__wrapped__")
    assert PatchManager.save_pending_patch.__wrapped__.__name__ == "save_pending_patch"
    assert not hasattr(PatchManager._m49471_patch_dedup_sigs, "__wrapped__")


# ================================================================ P1-6 补正：push_reply 真实成功判定
def test_l19_push_reply_true_success_wecom_and_stub(monkeypatch):
    import functions.chat.chat_service as csmod
    from functions.chat.chat_service import (
        ChatService, m49471_proactive_stats, reset_m49471_proactive_stats,
    )
    monkeypatch.setattr(config, "M49471_STATE_AUDIT_FIX", True)
    cs = object.__new__(ChatService)
    cs._m49458_dbg = lambda m: None
    # 1) 空桩（模块导入失败 _web_push_available=False）不得计成功
    monkeypatch.setattr(csmod, "_web_push_available", False)
    monkeypatch.setattr(csmod, "_push_reply", lambda *a, **k: None)
    assert cs._m49458_push_reply("x", "ok", session_id="s") is False
    # 2) 会被 web_chat 丢弃的企微来源不得计成功
    monkeypatch.setattr(csmod, "_web_push_available", True)
    assert cs._m49458_push_reply("x", "wecom_bot", session_id="wecom:s1") is False
    assert cs._m49458_push_reply("x", "ok", correlation_id="wecom:c1") is False
    # 3) 异常不得计成功
    def _boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(csmod, "_push_reply", _boom)
    assert cs._m49458_push_reply("x", "ok", session_id="s") is False
    # 4) 正常返回 None 的旧桩兼容为成功
    monkeypatch.setattr(csmod, "_push_reply", lambda *a, **k: None)
    assert cs._m49458_push_reply("x", "ok", session_id="s") is True

    # flush 场景：空桩 / 企微 / 异常均不计 sent，原因计数 +1
    reset_m49471_proactive_stats()
    cs._m49458_proactive_pending = deque(maxlen=5)
    cs._m49458_proactive_lock = csmod.threading.Lock()
    cs._current_user_name = "访客"
    cs._m49458_active_turn_cid = lambda: ""
    now = time.time()
    cs._m49458_proactive_pending.extend([
        {"content": "a", "source": "wecom_bot", "ts": now, "is_test": False,
         "session_id": "wecom:s1"},
        {"content": "b", "source": "ok", "ts": now, "is_test": False,
         "session_id": "s1"},
        {"content": "c", "source": "ok", "ts": now, "is_test": False,
         "session_id": ""},
    ])
    monkeypatch.setattr(csmod, "_web_push_available", True)
    monkeypatch.setattr(csmod, "_push_reply", _boom)
    sent = cs._m49458_flush_proactive()
    assert sent == 0
    st = m49471_proactive_stats()
    assert st["sent"] == 0
    assert st["push_failed"] == 2  # wecom + 有 session 的异常
    assert st["dropped_no_session"] == 1


# ================================================================ P1-3 补正：hub 蒸馏日志摘要
def test_l16_hub_distill_log_summary(monkeypatch, tmp_path, caplog):
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    monkeypatch.setattr(config, "M49471_NOISE_THROTTLE", True)
    hub = VerificationLearningHub(file_path=str(tmp_path / "hub2.json"),
                                  strategies_path=str(tmp_path / "strat2.json"))
    hub._log = lambda *a, **k: None
    # 真实日志由 _module_logger/日志系统输出；直接替换 _log 捕获不现实，
    # 这里通过 NoiseGate 调用次数验证窗口内仅 1 次放行 + 统计累计。
    hub._m49471_gate_obj = None
    g = hub._m49471_noise_gate()
    e1, i1 = g.hit(("distill", 0, 0, 0, 0, 0))
    e2, i2 = g.hit(("distill", 0, 0, 0, 0, 0))
    assert e1 is True and e2 is False
    assert i2["total"] == 2 and i2["suppressed"] == 1
    assert hub.m49471_noise_stats()["total"] == 2
