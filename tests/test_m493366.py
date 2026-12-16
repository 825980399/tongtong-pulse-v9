# -*- coding: utf-8 -*-
import queue
import pytest
import nucleus.llm.semantic_cache as sc
from organs.brain.PulseInnerWorld import PulseInnerWorld


def test_a135_process_pending_empty_no_silent_exc(monkeypatch):
    calls = []
    monkeypatch.setattr(sc, "silent_exc", lambda *a, **k: calls.append((a, k)))
    o = sc.SemanticCache.__new__(sc.SemanticCache)
    o._q = queue.Queue()
    assert o.process_pending() == 0
    assert calls == []


def test_a135_worker_loop_empty_no_silent_exc(monkeypatch):
    calls = []
    monkeypatch.setattr(sc, "silent_exc", lambda *a, **k: calls.append((a, k)))
    o = sc.SemanticCache.__new__(sc.SemanticCache)
    o._stop_flag = False
    o._worker = None
    state = {"n": 0}
    class _Q:
        def get(self, timeout=1.0):
            state["n"] += 1
            if state["n"] >= 2:
                o._stop_flag = True
            raise queue.Empty()
    o._q = _Q()
    o._worker_loop()
    assert state["n"] >= 2 and calls == []


def test_a134_reflection_fingerprint_dedup():
    o = PulseInnerWorld.__new__(PulseInnerWorld)
    logs = []
    o._log = lambda *a, **k: logs.append(str(a))
    o._inference_trace = [{"question": f"问题{i}", "method": "knowledge_retrieve"} for i in range(12)]
    o._insight_board = None
    o.node_pool = None
    calls = []
    o._cognitive_reflection = lambda: calls.append(1) or None
    assert o._run_periodic_reflection() is None
    assert o._run_periodic_reflection() is None
    assert len(calls) == 1
    assert any("跳过本轮周期认知反思" in x for x in logs)
    o._inference_trace.append({"question": "新问题", "method": "deep_think"})
    o._run_periodic_reflection()
    assert len(calls) == 2
