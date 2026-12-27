# -*- coding: utf-8 -*-
"""493.463 ②：A183 语义 LLM 配额耗尽降级 + 非字典返回有界重试。

覆盖：先查肺后查配额；配额耗尽不调 lung/不递增计数/不 record_llm_call、WARNING 带
used/limit/reset_in_s、影子 reject_reason=quota_exhausted；无 lung 不耗配额；
非字典首次+字典第二次最多 2 次调用成功；连续两次非字典最多 2 次返回 None 不抛、
影子 reject_reason=non_dict_response；返回 None 不重试；重试受同一配额上限约束；
本地分类结果不变；全部内存桩、不读写生产配额/data、不发真实 LLM 请求。
"""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.brain import PulseSemanticComprehension as PSM
from nucleus.qica.IntentChannels import ALL_INTENTS

PSC = PSM.PulseSemanticComprehension


class _Log:
    def __init__(self):
        self.rows = []

    def __call__(self, level, msg, *a, **k):
        self.rows.append((str(level), str(msg)))


class _FakeLung:
    model_name = "fake-model"

    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = 0

    def analyze_semantics(self, prompt):
        self.calls += 1
        if not self.seq:
            return {"intent": "知识查询", "method": "knowledge_retrieve",
                    "paths": ["/知识"], "confidence": 0.8}
        item = self.seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _psc(*, lung=None, used=0, limit=30, window_start=None, log=None):
    p = PSC.__new__(PSC)
    p.lung = lung
    p._log = log or _Log()
    p._intent_enum = ["知识查询"]
    p._api_lock = threading.Lock()
    p._api_call_window_start = (time.time() if window_start is None else window_start)
    p._api_call_count = used
    p._llm_call_count = 0
    p._api_call_limit_per_hour = limit
    return p


def _ctx(cid="cid-463-a183", content="测试问题"):
    return {
        "content": content, "user_name": "小林", "correlation_id": cid,
        "local_intent": "知识查询", "local_conf": 0.2,
        "local_method": "knowledge_retrieve", "local_paths": ["/知识"],
        "reason": "low_confidence", "enum": ["知识查询"],
    }


# ================================================================ T01
def test_t01_quota_exhausted_no_call_no_counter_structured_warning(monkeypatch):
    recorded = []
    monkeypatch.setattr(PSM, "record_llm_call",
                        lambda *a, **k: recorded.append((a, k)))
    log = _Log()
    lung = _FakeLung([{"intent": "知识查询"}])
    now = time.time()
    p = _psc(lung=lung, used=30, limit=30, window_start=now - 100.0, log=log)
    res = p._call_llm_for_semantics("测试问题", "小林")
    assert res is None
    assert lung.calls == 0
    assert p._api_call_count == 30
    assert p._llm_call_count == 0
    assert recorded == []
    warns = [m for lvl, m in log.rows if "WARNING" in lvl]
    assert warns and "used=30" in warns[-1] and "limit=30" in warns[-1], warns
    assert "reset_in_s=" in warns[-1], warns
    _rv = int(warns[-1].split("reset_in_s=")[-1].strip())
    assert 3400 <= _rv <= 3600, _rv
    assert p._m49463_get_call_reason() == "quota_exhausted"
    # 影子工作流对同一配额耗尽记明确拒绝原因
    row = p._m416_shadow_work(_ctx(cid="cid-463-quota"))
    assert row.get("state") == "rejected"
    assert row.get("reject_reason") == "quota_exhausted", row
    assert lung.calls == 0 and p._api_call_count == 30


# ================================================================ T02
def test_t02_no_lung_does_not_consume_quota(monkeypatch):
    recorded = []
    monkeypatch.setattr(PSM, "record_llm_call",
                        lambda *a, **k: recorded.append(1))
    log = _Log()
    p = _psc(lung=None, used=0, limit=5, log=log)
    assert p._call_llm_for_semantics("测试问题", "小林") is None
    assert p._api_call_count == 0 and p._llm_call_count == 0
    assert recorded == []
    assert p._m49463_get_call_reason() == "no_llm_result"
    row = p._m416_shadow_work(_ctx(cid="cid-463-nolung"))
    assert row.get("reject_reason") == "no_llm_result", row


# ================================================================ T03
def test_t03_non_dict_once_then_dict_retry_success(monkeypatch):
    recorded = []
    monkeypatch.setattr(PSM, "record_llm_call",
                        lambda *a, **k: recorded.append(1))
    lung = _FakeLung(["非字典字符串",
                      {"intent": "知识查询", "method": "knowledge_retrieve",
                       "paths": ["/知识"], "confidence": 0.8}])
    p = _psc(lung=lung, used=0, limit=5)
    res = p._call_llm_for_semantics("测试问题", "小林")
    assert isinstance(res, dict) and res.get("intent") == "知识查询"
    assert lung.calls == 2
    assert p._api_call_count == 2 and p._llm_call_count == 2
    assert len(recorded) == 2
    assert p._m49463_get_call_reason() == ""


# ================================================================ T04
def test_t04_two_non_dict_bounded_retry_returns_none_shadow_reason(monkeypatch):
    recorded = []
    monkeypatch.setattr(PSM, "record_llm_call",
                        lambda *a, **k: recorded.append(1))
    lung = _FakeLung(["坏1", "坏2", {"intent": "知识查询"}])
    p = _psc(lung=lung, used=0, limit=5)
    res = p._call_llm_for_semantics("测试问题", "小林")
    assert res is None
    assert lung.calls == 2 and len(recorded) == 2
    assert p._api_call_count == 2 and p._llm_call_count == 2
    assert p._m49463_get_call_reason() == "non_dict_response"
    # 影子工作流同样最多 2 次调用且 reject_reason=non_dict_response
    lung2 = _FakeLung(["坏1", "坏2"])
    p2 = _psc(lung=lung2, used=0, limit=5)
    row = p2._m416_shadow_work(_ctx(cid="cid-463-nondict"))
    assert row.get("state") == "rejected"
    assert row.get("reject_reason") == "non_dict_response", row
    assert lung2.calls == 2 and p2._api_call_count == 2


# ================================================================ T05
def test_t05_none_response_no_retry_and_retry_respects_quota(monkeypatch):
    recorded = []
    monkeypatch.setattr(PSM, "record_llm_call",
                        lambda *a, **k: recorded.append(1))
    # 返回 None：保持现有失败路径，不额外重试
    lung = _FakeLung([None, {"intent": "知识查询"}])
    p = _psc(lung=lung, used=0, limit=5)
    assert p._call_llm_for_semantics("测试问题", "小林") is None
    assert lung.calls == 1 and len(recorded) == 1
    assert p._m49463_get_call_reason() == "no_llm_result"
    # 重试受同一配额上限：limit=1 时首次 allowed，重试被配额拦
    lung2 = _FakeLung(["坏1", {"intent": "知识查询"}])
    p2 = _psc(lung=lung2, used=0, limit=1)
    assert p2._call_llm_for_semantics("测试问题", "小林") is None
    assert lung2.calls == 1 and p2._api_call_count == 1
    assert p2._m49463_get_call_reason() == "non_dict_response"
    # 异常兜底不抛
    lung3 = _FakeLung([RuntimeError("boom")])
    p3 = _psc(lung=lung3, used=0, limit=5)
    assert p3._call_llm_for_semantics("测试问题", "小林") is None
    assert p3._m49463_get_call_reason() == "no_llm_result"


# ================================================================ T06
class _QICA:
    def classify_internal(self, payload):
        return {"task_type": "知识查询", "suggested_method": "knowledge_retrieve",
                "knowledge_paths": ["/知识"], "channel": "fast"}


def _bare_sem(local_intent="知识查询", local_conf=0.20):
    s = PSC.__new__(PSC)
    s._lessons = {}
    s._lessons_lock = threading.Lock()
    s._lessons_file = os.path.join(str(_ROOT), "tests", "_unused_m49463_lessons.json")
    s._lesson_count = 0
    s._lesson_feedback_counter = 0
    s._lesson_feedback_interval = 5
    s._vl_hub = None
    s._api_lock = threading.Lock()
    s._api_call_window_start = time.time()
    s._api_call_count = 0
    s._llm_call_count = 0
    s._api_call_limit_per_hour = 30
    s._intent_enum = list(ALL_INTENTS)
    s.emits = []
    s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._save_lessons = lambda: None
    s._record_growth_comparison = lambda *a, **k: None
    s._feedback_lessons_to_qica = lambda: None
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    s._m424_is_test_payload = lambda p: False
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s.qica = _QICA()
    s._local_classify = lambda *a, **k: {
        "intent_type": local_intent, "suggested_method": "knowledge_retrieve",
        "knowledge_paths": ["/知识"], "channel": "fast",
        "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: local_conf
    return s


def test_t06_local_result_unchanged_on_quota_and_nondict(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49416_SEMANTIC_SHADOW_ASYNC", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_R0_PROPOSAL_SHADOW", False, raising=False)
    monkeypatch.setattr(PSM, "record_llm_call", lambda *a, **k: None)
    # 配额耗尽：本地分类结果不变
    s = _bare_sem()
    s.lung = _FakeLung([{"intent": "知识查询"}])
    s._api_call_count = 30
    r = s._on_semantic_classify({
        "content": "测试本地分类不变", "user_name": "小林",
        "correlation_id": "cid-463-local-quota", "session_id": "sess-463"})
    payload = [p for _et, p, _k in s.emits if "intent_type" in p][-1]
    assert r.get("status") == "classified", r
    assert r.get("intent_type") == "知识查询", r
    assert payload.get("intent_type") == "知识查询"
    assert payload.get("confidence") == pytest.approx(0.20)
    assert payload.get("llm_gate_reason") == "quota_exhausted", payload
    assert s.lung.calls == 0 and s._api_call_count == 30
    # 连续非字典：本地分类结果仍不变，gate_reason=non_dict_response
    s2 = _bare_sem()
    s2.lung = _FakeLung(["坏1", "坏2"])
    r2 = s2._on_semantic_classify({
        "content": "测试本地分类不变二", "user_name": "小林",
        "correlation_id": "cid-463-local-nondict", "session_id": "sess-463"})
    payload2 = [p for _et, p, _k in s2.emits if "intent_type" in p][-1]
    assert r2.get("status") == "classified", r2
    assert payload2.get("intent_type") == "知识查询"
    assert payload2.get("confidence") == pytest.approx(0.20)
    assert payload2.get("llm_gate_reason") == "non_dict_response", payload2
    assert s2.lung.calls == 2


# ================================================================ T07
def test_t07_control_coverage_call_counts_match_expectation(monkeypatch):
    recorded = []
    monkeypatch.setattr(PSM, "record_llm_call",
                        lambda *a, **k: recorded.append(1))
    cases = [
        # (lung seq, used, limit, expect_ret, expect_calls, expect_records)
        ([{"intent": "知识查询"}], 0, 5, dict, 1, 1),
        (["坏1", {"intent": "知识查询"}], 0, 5, dict, 2, 2),
        (["坏1", "坏2"], 0, 5, type(None), 2, 2),
        ([None, {"intent": "知识查询"}], 0, 5, type(None), 1, 1),
        (["坏1", {"intent": "知识查询"}], 0, 1, type(None), 1, 1),
        ([{"intent": "知识查询"}], 30, 30, type(None), 0, 0),
    ]
    n_checked = 0
    total_calls = 0
    for idx, (seq, used, limit, expect_type, expect_calls, expect_recs) in enumerate(cases):
        before = len(recorded)
        lung = _FakeLung(list(seq))
        p = _psc(lung=lung, used=used, limit=limit)
        out = p._call_llm_for_semantics("测试问题", "小林")
        n_checked += 1
        if expect_type is type(None):
            assert out is None, (idx, out)
        else:
            assert isinstance(out, expect_type), (idx, out)
        assert lung.calls == expect_calls, (idx, lung.calls, expect_calls)
        assert len(recorded) - before == expect_recs, (idx, len(recorded) - before)
        assert p._api_call_count == used + expect_calls, (idx, p._api_call_count)
        assert p._llm_call_count == expect_calls, (idx, p._llm_call_count)
        total_calls += lung.calls
    assert n_checked == len(cases) == 6
    assert total_calls == 7
    assert len(recorded) == 7
