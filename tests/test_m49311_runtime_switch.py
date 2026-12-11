# -*- coding: utf-8 -*-
"""★493.311 刀3/刀4 运行时证据：关=0 次新调用、开=1 次，返回完全相等。"""
from __future__ import annotations

import time
import types

import config
import nucleus.reasoning.StrategySelector as ss
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _iw_and_ctx():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._m456_intent_shadow = lambda *a, **k: None
    iw._m269_lookup_experience = lambda q: "Q→A"
    iw._trace_inference = lambda *a, **k: None
    iw._emit = lambda *a, **k: None
    ctx = types.SimpleNamespace(
        question="Q", payload={}, user_name="u", correlation_id="c",
        _reasoning_start_time=time.time(), _question_complexity=0.5)
    return iw, ctx


def _run(monkeypatch, on: bool):
    calls = {"n": 0}

    class _S:
        def select_strategy(self, *a, **k):
            calls["n"] += 1
            return {"strategy": "rule_reason", "confidence": 0.8,
                    "cost": 1, "reason": "probe"}

    monkeypatch.setattr(ss, "get_strategy_selector", lambda: _S())
    monkeypatch.setattr(config, "ENABLE_M49311_MULTIROUTE", on, raising=False)
    iw, ctx = _iw_and_ctx()
    out = iw._m456_request_core(ctx, {})
    return calls["n"], out, ctx


def test_switch_off_zero_new_calls_and_return_identical(monkeypatch):
    n_off, out_off, _ = _run(monkeypatch, False)
    n_on, out_on, ctx_on = _run(monkeypatch, True)
    assert n_off == 0
    assert n_on == 1
    assert out_off == out_on
    assert ctx_on.payload.get("_m311_candidates") and \
        len(ctx_on.payload["_m311_candidates"]) == 1
