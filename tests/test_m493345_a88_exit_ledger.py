# -*- coding: utf-8 -*-
import pytest
import config as _cfg349


@pytest.fixture(autouse=True)
def _nodry349(monkeypatch):
    monkeypatch.setattr(_cfg349, "CONVERSATION_POOL_DRY_RUN", False)


import threading
from types import SimpleNamespace
from organs.brain.PulseCortex import PulseCortex
from nucleus.observation import output_quality as oq
from nucleus.observation import pool_gate
from organs.brain.pulse_inner_world_support import (
    _m344_should_pool, _m344_local_relevance)


def _cortex(calls):
    c = PulseCortex.__new__(PulseCortex)
    c._m345_dialog_ctx = {}
    c._m345_ledgered = {}
    c._m345_lock = threading.Lock()
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    class IW:
        def _record_conversation(self, *a, **k):
            calls.append(a)
    c.inner_world = IW()
    c._m345_dialog_ctx["cid1"] = {"question": "你的胃怎么消化", "user_name": "小林",
                                  "ts": __import__("time").time()}
    return c


def setup_function():
    oq.clear()


def test_exit_records_once():
    calls = []; c = _cortex(calls)
    p = {"source": "cortex", "correlation_id": "cid1", "confidence": 0.9,
         "content": "胃通过胃酸与蠕动消化食物。"}
    c._m345_ledger_dialog(p, {})
    assert len(calls) == 1


def test_initiative_skipped():
    calls = []; c = _cortex(calls)
    c._m345_ledger_dialog({"source": "initiative_silence_timeout", "correlation_id": "cid1",
                           "confidence": 0.9, "content": "x" * 20}, {})
    assert calls == []


def test_dedup_same_cid():
    calls = []; c = _cortex(calls)
    p = {"source": "cortex", "correlation_id": "cid1", "confidence": 0.9,
         "content": "胃通过胃酸与蠕动消化食物。"}
    c._m345_ledger_dialog(p, {}); c._m345_ledger_dialog(p, {})
    assert len(calls) == 1


def test_no_cid_skipped():
    calls = []; c = _cortex(calls)
    c._m345_ledger_dialog({"source": "cortex", "confidence": 0.9,
                           "content": "x" * 20}, {})
    assert calls == []


def test_low_relevance_blocks_and_logs():
    calls = []; rows = []; c = _cortex(calls)
    c._log = lambda *a, **k: rows.append(str(a))
    c._m345_dialog_ctx["cid1"]["question"] = "今天天气怎么样"
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "cid1",
                           "confidence": 0.9, "content": "模板复读与问题无关。"}, {})
    assert calls == []
    assert any("[493.344][入池闸]" in x for x in rows)


def test_consistency_with_support_8_groups():
    rows = [
        ("答案" * 10, 10, 0.9, 0.5, 0.6, 0.6),
        ("答案" * 10, 10, 0.9, 0.5, 0.59, 0.6),
        ("答案" * 10, 10, 0.9, 0.5, None, 0.6),
        ("短", 1, 0.3, 0.3, 0.1, 0.6),
        ("答案" * 10, 10, 0.4, 0.5, 0.9, 0.6),
        ("答案" * 10, 20, 0.9, 0.5, 0.9, 0.6),
        ("答案" * 10, 10, 0.9, 0.5, 1.0, 0.6),
        ("答案" * 10, 10, 0.9, 0.5, 0.0, 0.6),
    ]
    for a in rows:
        assert pool_gate.should_pool(*a) == _m344_should_pool(*a)
    for q, ans in (("你是谁", "我是曈曈。"), ("你的胃怎么消化", "今天天气不错")):
        assert pool_gate.local_relevance(q, ans) == _m344_local_relevance(q, ans)
