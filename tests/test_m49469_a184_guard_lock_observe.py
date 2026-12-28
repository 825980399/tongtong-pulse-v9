# -*- coding: utf-8 -*-
"""493.469 A184-5 共振暖机移锁 + A184-6 锁/阶段结构化观测。"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections import deque

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.field.InfoField import InfoField
from nucleus.observability import lock_budget
from nucleus.observability.stage_observe import (
    get_thread_lock_wait,
    observe_stage,
    set_thread_lock_wait,
)
from nucleus.synapsys.ResonanceEngine import ResonanceEngine
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension
from organs.core.PulseMetricsCollector import PulseMetricsCollector


class _Pool:
    def __init__(self, nodes):
        self._nodes = list(nodes)

    def get_all(self):
        return list(self._nodes)


class _Node(dict):
    pass


def _mk_node(nid="n1", value="污染内容"):
    return _Node({"node_id": nid, "value": value, "keywords": ["k"], "space_path": "/x"})


class _SlowTagger:
    def __init__(self, delay=0.35, fail=False):
        self.delay = delay
        self.fail = fail
        self.scan_calls = 0
        self.active = 0
        self.max_active = 0
        self.scanned_nodes = []
        self._lk = threading.Lock()

    def scan_pool(self, pool, log_fn=None):
        with self._lk:
            self.scan_calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(self.delay)
            if self.fail:
                raise RuntimeError("scan boom")
            self.scanned_nodes = list(pool.get_all())
            for _n in self.scanned_nodes:
                _n["quality_flag"] = "polluted"
            return {"scanned": len(self.scanned_nodes), "polluted": len(self.scanned_nodes),
                    "suspect": 0, "clean": 0}
        finally:
            with self._lk:
                self.active -= 1

    def downweight_factor(self, node):
        return 0.3 if node.get("quality_flag") == "polluted" else 1.0

    def classify(self, node):
        return ("polluted", "E1:显式标记(polluted)") if node.get("quality_flag") == "polluted" else ("clean", "")


class _Guard:
    def __init__(self, delay=0.05):
        self.delay = delay
        self.scan_calls = 0

    def scan_all(self, nodes=None, path_prefix="", legacy_prefixes=()):
        self.scan_calls += 1
        time.sleep(self.delay)
        return {"nodes": {"polluted": len(nodes or [])}, "duplicates": {"groups": 0},
                "experience": {"polluted": 0, "total": 0}}

    def scan_experience_files(self, mark=False):
        return []


def _mk_engine(pool, tagger, guard):
    eng = ResonanceEngine()
    eng.node_pool = pool
    eng._check_polarity_block = lambda q: False
    eng._build_semantic_map = lambda *a, **k: {}
    eng._build_rule_map = lambda *a, **k: {}
    eng._knowledge_timeliness_enabled = lambda: False
    eng._get_semantic_cfg = lambda: {}
    eng._calculate_dimensions = lambda q, n, sm, rm: {
        "memory": 1.0, "space": 0.0, "logic": 0.0, "time": 0.0, "state": 0.0}
    eng._get_pollution_tagger = lambda: tagger
    eng._get_data_quality_guard = lambda: guard
    return eng


# ================================================================ A184-5
def test_t01_first_resonate_async_no_block_then_matches_old_score(monkeypatch):
    monkeypatch.setattr(config, "A184_WARM_GUARD_OUT_OF_LOCK", True, raising=False)
    node = _mk_node("n_warm_1")
    pool = _Pool([node])
    tagger = _SlowTagger(delay=0.35)
    guard = _Guard(delay=0.05)
    eng = _mk_engine(pool, tagger, guard)
    t0 = time.perf_counter()
    r1 = eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.2, f"首次 resonate 被全量扫描阻塞 {elapsed:.3f}s"
    base = ResonanceEngine.WEIGHTS["memory"] * 1.0
    assert r1 and abs(r1[0]["score"] - round(base, 4)) < 1e-6, r1  # 暖机未完成跳过降权
    assert tagger.scan_calls <= 1 and guard.scan_calls <= 1
    th = eng._warm_guard_thread
    assert th is not None
    th.join(timeout=3.0)
    assert not th.is_alive()
    assert eng._warm_guard_done is True, eng._m49469_warm_guard_snapshot()
    assert tagger.scan_calls == 1 and guard.scan_calls == 1
    assert tagger.scanned_nodes and tagger.scanned_nodes[0]["quality_flag"] == "polluted"
    # 暖机完成后降权分数与旧同步路径一致（0.3 × base）
    r2 = eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    assert abs(r2[0]["score"] - round(base * 0.3, 4)) < 1e-6, r2

    # 旧同步路径（回滚开关 False）同因子结果
    monkeypatch.setattr(config, "A184_WARM_GUARD_OUT_OF_LOCK", False, raising=False)
    eng_old = _mk_engine(_Pool([node]), _SlowTagger(delay=0.0), _Guard(delay=0.0))
    r_old = eng_old.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    assert abs(r_old[0]["score"] - r2[0]["score"]) < 1e-6, (r_old, r2)


def test_t02_repeat_trigger_no_concurrent_scan(monkeypatch):
    monkeypatch.setattr(config, "A184_WARM_GUARD_OUT_OF_LOCK", True, raising=False)
    node = _mk_node("n_warm_2")
    pool = _Pool([node])
    tagger = _SlowTagger(delay=0.25)
    guard = _Guard(delay=0.01)
    eng = _mk_engine(pool, tagger, guard)
    eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    eng._m49469_maybe_start_warm_guard()
    th = eng._warm_guard_thread
    assert th is not None
    th.join(timeout=3.0)
    assert not th.is_alive()
    assert tagger.scan_calls == 1 and tagger.max_active == 1, tagger.__dict__
    assert eng._warm_guard_attempts == 1
    assert eng._warm_guard_done is True


def test_t03_warmup_error_safe_retry_capped(monkeypatch):
    monkeypatch.setattr(config, "A184_WARM_GUARD_OUT_OF_LOCK", True, raising=False)
    node = _mk_node("n_warm_err")
    pool = _Pool([node])
    tagger = _SlowTagger(delay=0.01, fail=True)
    guard = _Guard(delay=0.01)
    eng = _mk_engine(pool, tagger, guard)
    r = eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    assert r, "暖机异常不得阻断主链"
    th = eng._warm_guard_thread
    th.join(timeout=3.0)
    assert eng._warm_guard_done is False
    assert "tagger" in (eng._warm_guard_error or "")
    assert eng._warm_guard_attempts == 1
    # 可重试直到 3 次上限，之后不再无限重跑
    for _i in range(4):
        eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
        th2 = eng._warm_guard_thread
        if th2 is not None and th2.is_alive():
            th2.join(timeout=3.0)
    assert eng._warm_guard_attempts == 3, eng._warm_guard_attempts
    assert tagger.scan_calls == 3


# ================================================================ A184-6
def test_t04_stage_observe_format_fields_and_switch(caplog, monkeypatch):
    monkeypatch.setattr(config, "A184_LOCK_STAGE_OBSERVE", True, raising=False)
    set_thread_lock_wait(7.5)
    assert get_thread_lock_wait() == pytest.approx(7.5)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pulse.module.stage_observe"):
        rec = observe_stage("unit.event", "ok", 12.34, budget_ms=10000,
                            degraded=False, fallback=False, ext_io_ms=3.21)
    assert rec is not None and rec["event"] == "unit.event"
    msgs = [r.getMessage() for r in caplog.records if "[A184-6][stage]" in r.getMessage()]
    assert len(msgs) == 1, msgs
    line = msgs[0]
    for key in ("event=unit.event", "stage=ok", "dur_ms=", "lock_wait_ms=7.5",
                "budget_ms=10000", "degraded=False", "fallback=False", "ext_io_ms=3.2"):
        assert key in line, (key, line)
    # 关闭开关：无新增日志
    monkeypatch.setattr(config, "A184_LOCK_STAGE_OBSERVE", False, raising=False)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pulse.module.stage_observe"):
        rec2 = observe_stage("unit.event", "ok", 1.0, budget_ms=1)
    assert rec2 is None
    assert not [r for r in caplog.records if "[A184-6][stage]" in r.getMessage()]


def _mk_sem(monkeypatch, lung):
    sem = PulseSemanticComprehension.__new__(PulseSemanticComprehension)
    sem.lung = lung
    sem._log = lambda *a, **k: None
    sem._m49463_set_call_reason = lambda r: None
    sem._m49463_quota_peek = lambda: (True, 0, 100, 60)
    sem._m49463_reserve_quota = lambda: (True, 0, 100, 60)
    sem._build_semantic_prompt = lambda c, ints=None: "prompt"
    sem._get_intent_enum = lambda: ["知识查询"]
    return sem


def test_t05_semantic_stage_log_success_and_degraded(caplog, monkeypatch):
    monkeypatch.setattr(config, "A184_LOCK_STAGE_OBSERVE", True, raising=False)

    class _LungOk:
        def analyze_semantics(self, prompt):
            return {"intent": "知识查询", "method": "knowledge_retrieve"}

    sem = _mk_sem(monkeypatch, _LungOk())
    set_thread_lock_wait(2.5)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pulse.module.stage_observe"):
        r = sem._call_llm_for_semantics("问题", "小林")
    assert r and r.get("intent") == "知识查询"
    msgs = [x.getMessage() for x in caplog.records if "[A184-6][stage]" in x.getMessage()]
    assert len(msgs) == 1, msgs
    assert "event=semantic.analyze" in msgs[0] and "stage=ok" in msgs[0]
    assert "lock_wait_ms=2.5" in msgs[0] and "degraded=False" in msgs[0]

    class _LungBoom:
        def analyze_semantics(self, prompt):
            raise RuntimeError("timeout")

    sem2 = _mk_sem(monkeypatch, _LungBoom())
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pulse.module.stage_observe"):
        r2 = sem2._call_llm_for_semantics("问题", "小林")
    assert r2 is None
    msgs2 = [x.getMessage() for x in caplog.records if "[A184-6][stage]" in x.getMessage()]
    assert len(msgs2) == 1, msgs2
    assert "event=semantic.analyze" in msgs2[0] and "stage=llm_error" in msgs2[0]
    assert "degraded=True" in msgs2[0] and "ext_io_ms=" in msgs2[0]

    # 关闭开关：不再产生新增阶段日志
    monkeypatch.setattr(config, "A184_LOCK_STAGE_OBSERVE", False, raising=False)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pulse.module.stage_observe"):
        sem._call_llm_for_semantics("问题", "小林")
    assert not [x for x in caplog.records if "[A184-6][stage]" in x.getMessage()]


def test_t06_branch_stage_log_degraded_path(caplog, monkeypatch):
    monkeypatch.setattr(config, "A184_LOCK_STAGE_OBSERVE", True, raising=False)
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._m31_branch_endpoint = lambda: None
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pulse.module.stage_observe"):
        out = iw._generate_branch_with_model("问题", "架构分析", "分析")
    assert out is None
    msgs = [x.getMessage() for x in caplog.records if "[A184-6][stage]" in x.getMessage()]
    assert len(msgs) == 1, msgs
    assert "event=branch.generate" in msgs[0] and "stage=no_endpoint" in msgs[0]
    assert "degraded=True" in msgs[0] and "budget_ms=" in msgs[0]


def test_t07_lock_wait_stats_and_health_snapshot_block(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M479_LOCK_WAIT_PROBE", True, raising=False)
    monkeypatch.setattr(config, "A184_LOCK_STAGE_OBSERVE", True, raising=False)
    info = InfoField.__new__(InfoField)
    info._m479_lw_lock = threading.Lock()
    info._m479_lock_wait = {}
    info._m49469_lock_samples = deque(maxlen=2048)
    # 纯函数：空样本
    assert lock_budget.summarize_lock_waits([]) == {
        "samples": 0, "p95_ms": 0.0, "max_ms": 0.0, "avg_ms": 0.0}
    # 通过旧记录入口喂样本（只计一次）
    info._m479_note_lock_wait("器官A", 5.0)
    st1 = info.get_lock_wait_stats()
    assert st1["samples"] == 1 and st1["max_ms"] == 5.0 and st1["p95_ms"] == 5.0, st1
    # 假样本 20 个：1..19,100 -> nearest-rank p95 = 19, max=100
    vals = list(range(1, 20)) + [100.0]
    info._m49469_lock_samples = deque(vals)
    st = info.get_lock_wait_stats()
    assert st["samples"] == 20 and st["p95_ms"] == 19.0 and st["max_ms"] == 100.0, st
    block = PulseMetricsCollector._m49469_organ_lock_wait_block(info)
    assert block["samples"] == 20 and block["p95_ms"] == 19.0 and block["max_ms"] == 100.0, block
    assert block["p95_ms"] == 19.0 and block["max_ms_overall"] == 100.0
    assert "per_organ" in block and "器官A" in block["per_organ"]
    # 旧 per_organ 字段保留
    assert block["per_organ"]["器官A"]["count"] == 1
