# -*- coding: utf-8 -*-
import json, os, time
import pytest
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as P
from nucleus import runtime_marker as rm
import nucleus.crash_log as cl

POS = [
    "你能不能感受到自己的变化？",
    "你的整体协作性，你有没有感觉哪里不对的？",
    "你的自身回答出现问题与回复不相关的情况",
]
NEG = [
    "你现在感觉如何", "你自己是谁", "你能做什么", "今天天气怎么样",
    "帮我算一下这个工程的钢筋量", "周口商水牧原充电桩项目的单价是多少", "这条电缆的载流量怎么算",
]


def test_a79_pos_neg_10_samples():
    assert [P._m355_is_self_eval(q) for q in POS] == [True, True, True]
    assert [P._m355_is_self_eval(q) for q in NEG] == [False] * 7


def _sem():
    o = P.__new__(P)
    o._log = lambda *a, **k: logs.append((a, k))
    o._emit = lambda *a, **k: None
    o._claim_classify_once = lambda cid: True
    o._classify_count = 0
    o._confidence_threshold = 0.7
    o._low_confidence_count = 0
    o._sample_counter = 0
    o._sample_interval = 100
    o._sample_count = 0
    o._local_classify = lambda *a, **k: {
        "intent_type": "身份确认", "suggested_method": "rule_reason",
        "knowledge_paths": ["/认同"], "channel": "rule"}
    o._calculate_confidence = lambda lr, c: 0.2
    o._get_intent_enum = lambda: ["一般对话", "身份确认"]
    o._call_llm_for_semantics = lambda c, u: spy.append((c, u)) or None
    return o

logs = []; spy = []


def test_a79_real_classify_blocks_and_logs():
    global logs, spy; logs = []; spy = []
    o = _sem()
    r = o._on_semantic_classify({"content": POS[1], "user_name": "小林", "correlation_id": "c1"})
    assert r["llm_used"] is False and spy == []
    assert any("[493.355][A79] 自评类输入本地拦截" in str(x) for x in logs)


def test_a79_real_classify_non_self_goes_llm():
    global logs, spy; logs = []; spy = []
    o = _sem()
    r = o._on_semantic_classify({"content": "你现在感觉如何", "user_name": "小林", "correlation_id": "c2"})
    assert r["llm_used"] is True and len(spy) == 1


def test_knife2_one_scope_ok_line():
    n = sum(1 for l in open("nucleus/evolution/approval_bridge.py", encoding="utf-8")
            if l.strip() == "_scope_ok, _scope_why = scope_ok(patch)")
    assert n == 1


def test_knife3_marker(tmp_path, monkeypatch):
    p = tmp_path / "runtime_started.json"
    monkeypatch.setenv("PULSE_RUNTIME_STARTED_PATH", str(p))
    assert rm.mark_started() is None and p.exists()
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["pid"] == os.getpid() and "started_at" in d
    prev = rm.mark_started()
    assert prev and prev["pid"] == os.getpid()
    rm.clear_started(); assert not p.exists()


def test_knife5_crash_header_and_rotation(tmp_path, monkeypatch):
    p = tmp_path / "crash.log"
    monkeypatch.setenv("PULSE_CRASH_LOG", str(p))
    cl.write_segment("SEG1")
    txt = p.read_text(encoding="utf-8")
    assert "=== crash segment ===" in txt and "SEG1" in txt
    # 2MB 轮转
    p.write_bytes(b"x" * (cl.MAX_BYTES + 10))
    cl.write_segment("SEG2")
    assert (tmp_path / "crash.log.1").exists()
    assert "SEG2" in p.read_text(encoding="utf-8")
