# -*- coding: utf-8 -*-
"""★493.471 L07–L13 对话质量单测（全部 tmp/内存桩隔离，不写生产 data/logs）。"""
from __future__ import annotations

import json
import os
import sys
import time
import types

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus.qica.QICA import QICA, m49471_qica_shadow_stats


def _iw():
    iw = PulseInnerWorld("内在世界")
    iw.node_pool = None
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._emit = lambda *a, **k: None
    return iw


def _ctx(question: str):
    return types.SimpleNamespace(
        question=question, user_name="测试用户", correlation_id="cid-l471",
        payload={}, _reasoning_start_time=time.time(),
        _question_complexity=0.1, _memory_context={})


# ================================================================ L07
def test_l07_health_check_enhanced_phrases_and_target(monkeypatch):
    iw = _iw()
    iw.node_pool = types.SimpleNamespace(get_stats=lambda: {
        "total_nodes": 5, "evol_distribution": {"L1": 2, "L2": 2, "L3": 1},
        "instinct_count": 0})
    iw._contradiction_tracking = []
    iw._inference_count = 0

    monkeypatch.setattr(config, "M49471_HEALTH_CHECK_ENHANCED", False)
    assert iw._detect_health_check(_ctx("全身体检")) is None
    monkeypatch.setattr(config, "M49471_HEALTH_CHECK_ENHANCED", True)
    r = iw._detect_health_check(_ctx("请做一次全身体检"))
    assert isinstance(r, dict) and r.get("status") == "health_check"
    assert "知识健康评估" in r.get("answer", "")
    assert "总节点 5 个" in r.get("answer", "")
    # 外部对象不抢答
    assert iw._detect_health_check(_ctx("帮我检查一下汽车的健康")) is None
    assert iw._detect_health_check(_ctx("检查知识库健康")) is not None

    assert iw._assess_knowledge_health(include_ok=False) is None
    s = iw._assess_knowledge_health(include_ok=True)
    assert s and "总节点 5 个" in s and "L1感知 2" in s


# ================================================================ L08
def test_l08_memory_quality_decouple(monkeypatch):
    rec = PulseInnerWorld._m49468_memory_recallable
    low = {"question": "编的兜底", "is_low_quality": True, "recall_allowed": True}
    monkeypatch.setattr(config, "M49471_MEMORY_QUALITY_DECOUPLE", False)
    assert rec(low) is False
    monkeypatch.setattr(config, "M49471_MEMORY_QUALITY_DECOUPLE", True)
    assert rec(low) is False  # 旧条目无 user_statement 仍按旧过滤
    assert rec({**low, "user_statement": "用户真实问题"}) is True
    assert rec({**low, "user_statement": "用户真实问题",
                "recall_allowed": False}) is False

    iw = _iw()
    iw._memory_relevance_threshold = 0.1
    iw._context_snapshot = None
    iw._conversation_memory = [{
        "user_name": "u1", "question": "当时没能给出可靠回答",
        "user_statement": "苹果的营养价值",
        "keywords": ["营养价值"], "answer_low_quality": True,
        "is_low_quality": True, "recall_allowed": True, "timestamp": 1.0,
    }]
    monkeypatch.setattr(config, "M49471_MEMORY_QUALITY_DECOUPLE", False)
    assert iw._query_conversation_memory("营养价值", "u1")["has_memory"] is False
    monkeypatch.setattr(config, "M49471_MEMORY_QUALITY_DECOUPLE", True)
    res = iw._query_conversation_memory("营养价值", "u1")
    assert res["has_memory"] is True
    assert res["best_match"]["user_statement"] == "苹果的营养价值"


# ================================================================ L09
def test_l09_meta_dialog_object_guard(monkeypatch):
    iw = _iw()
    iw._read_life_state_for_answer = lambda: "模拟状态正常"
    monkeypatch.setattr(config, "M49471_META_DIALOG_OBJECT_GUARD", False)
    old = iw._meta_dialog_answer("你的浏览器是不是不稳定")
    assert isinstance(old, str) and "模拟状态正常" in old
    monkeypatch.setattr(config, "M49471_META_DIALOG_OBJECT_GUARD", True)
    assert iw._meta_dialog_answer("你的浏览器是不是不稳定") is None
    assert iw._meta_dialog_answer("你的节点池现在正常吗") is None
    pos = iw._meta_dialog_answer("你现在状态正常吗")
    assert isinstance(pos, str) and "模拟状态正常" in pos


def test_l09_emotion_suffix_clean(monkeypatch):
    iw = _iw()
    monkeypatch.setattr(config, "M49471_EMOTION_SUFFIX_CLEAN", False)
    assert iw._m49471_suffix_clean_on() is False
    monkeypatch.setattr(config, "M49471_EMOTION_SUFFIX_CLEAN", True)
    assert iw._m49471_suffix_clean_on() is True
    j = iw._m49471_join_suffix
    out = j("今天天气不错。。。！！", "希望你开心。")
    assert out == "今天天气不错。希望你开心。"
    assert "。。" not in out and "！！" not in out
    # 同句不重复追加
    assert j("今天很开心。", "今天很开心。") == "今天很开心。"
    # 仅标点残句不产生空拼接
    _j = j("好的", "！！")
    assert _j in ("好的！", "好的。") and "！！" not in _j


# ================================================================ L10
def test_l10_qica_tech_lock_guard_and_shadow(monkeypatch):
    q = QICA()
    monkeypatch.setattr(config, "M49471_QICA_TECH_LOCK_GUARD", False)
    a1 = q._apply_intent_refine("测试暗号是什么", {
        "task_type": "一般对话", "fusion": {}, "raw_input": "测试暗号是什么"})
    assert a1.get("refined_by") == "m269_tech_lock"
    monkeypatch.setattr(config, "M49471_QICA_TECH_LOCK_GUARD", True)
    a2 = q._apply_intent_refine("测试暗号是什么", {
        "task_type": "一般对话", "fusion": {}, "raw_input": "测试暗号是什么"})
    assert a2.get("refined_by") != "m269_tech_lock"
    a3 = q._apply_intent_refine("这个函数的测试代码报错了", {
        "task_type": "一般对话", "fusion": {}, "raw_input": "这个函数的测试代码报错了"})
    assert a3.get("task_type") == "技术推理"
    assert a3.get("refined_by") == "m269_tech_lock"

    # N8 影子：单独开关，只计数不外发/不改 refined_by
    monkeypatch.setattr(config, "M49471_QICA_TECH_LOCK_GUARD", False)
    monkeypatch.setattr(config, "M49471_QICA_TECH_LOCK_SHADOW", True)
    before = m49471_qica_shadow_stats()["evaluated"]
    a4 = q._apply_intent_refine("测试暗号是什么", {
        "task_type": "一般对话", "fusion": {}, "raw_input": "测试暗号是什么"})
    after = m49471_qica_shadow_stats()
    assert after["evaluated"] > before
    # guard 关时影子不改变原锁判定
    assert a4.get("refined_by") == "m269_tech_lock"


def test_l10_qica_concept_guard_filters_unrelated(monkeypatch):
    iw = _iw()
    node = types.SimpleNamespace(
        node_id="n1", value="营养价值 苹果的营养价值很高 营养价值 香蕉种植",
        keywords=["营养价值", "香蕉种植"], evol_level="L2")
    iw.node_pool = types.SimpleNamespace(
        query=lambda **k: [node] if k.get("evol_level") == "L2" else [])
    iw._detect_pattern_in_nodes = lambda top: ""
    iw._is_clean_concept = lambda s: bool(s) and len(s) >= 2
    iw._log = lambda *a, **k: None
    iw._emit = lambda *a, **k: None
    iw._fallback_answer = lambda q: "__fallback__"
    monkeypatch.setattr(config, "M49471_QICA_CONCEPT_TEMPLATE_GUARD", False)
    ans_off = iw._contemplative_reason("苹果的营养价值是什么")
    assert isinstance(ans_off, str) and ans_off != "__fallback__"
    monkeypatch.setattr(config, "M49471_QICA_CONCEPT_TEMPLATE_GUARD", True)
    ans_on = iw._contemplative_reason("苹果的营养价值是什么")
    assert isinstance(ans_on, str)
    head_off = ans_off.split("更深入")[0]
    head_on = ans_on.split("更深入")[0]
    assert "香蕉种植" in head_off and "香蕉种植" not in head_on


# ================================================================ L11
class _FakeEnc:
    def encode_one(self, text):
        return [1.0, 0.0, 0.0]


def test_l11_semantic_cache_guard_and_reject_stats(monkeypatch, tmp_path):
    from nucleus.llm.semantic_cache import SemanticCache

    monkeypatch.setattr(config, "M49471_SEMANTIC_CACHE_GUARD", False)
    c0 = SemanticCache(base_dir=str(tmp_path / "c0"), encoder=_FakeEnc(),
                       auto_start=False)
    assert c0.add("苹果的营养价值", "富含维生素")
    r0 = c0.lookup("完全无关的问题")
    assert r0 and r0.get("hit") is True  # 旧行为：高相似即命中

    monkeypatch.setattr(config, "M49471_SEMANTIC_CACHE_GUARD", True)
    monkeypatch.setattr(config, "M49471_SEMANTIC_CACHE_MIN_SIM", 0.995)
    c1 = SemanticCache(base_dir=str(tmp_path / "c1"), encoder=_FakeEnc(),
                       auto_start=False)
    assert c1.add("苹果的营养价值", "富含维生素")
    r1 = c1.lookup("完全无关的问题")
    assert r1 and r1.get("hit") is False
    assert r1.get("reject_reason") == "different_query"
    st = c1.m49471_reject_stats()
    assert st["counts"].get("different_query", 0) >= 1
    # 完整同 query 命中
    r2 = c1.lookup("苹果的营养价值")
    assert r2 and r2.get("hit") is True and r2.get("similarity", 0) >= 0.99

    # 场景不符拒绝
    assert c1.add("def foo(x): return x", "ok")
    r3 = c1.lookup("今天心情很好")
    assert r3 is not None and r3.get("hit") is False


def test_l11_proposal_summary_retained(monkeypatch):
    from nucleus.llm.semantic_cache import (
        build_proposal_summary, get_proposal_summary,
        m49471_proposal_summary_stats, remember_proposal_summary,
    )
    s = build_proposal_summary(
        {"intent": "知识查询", "method": "knowledge_retrieve",
         "paths": ["/知识"], "conclusion": "简短关键结论", "response": "很长的回答原文不应原样外发"},
        local_intent="一般对话", local_method="cognitive_compute",
        reject_reason="gate_rejected", gate_ok=False)
    assert s and s["intent"] == "知识查询"
    assert s["reject_reason"] == "gate_rejected"
    assert s["key_conclusion"] == "简短关键结论"
    assert remember_proposal_summary("cid-l11-a", s, session_key="s-l11")
    got = get_proposal_summary("cid-l11-a")
    assert got and got["intent"] == "知识查询" and got["gate_ok"] is False
    assert get_proposal_summary("", session_key="s-l11")["correlation_id"] == "cid-l11-a"
    assert m49471_proposal_summary_stats()["size"] >= 1


# ================================================================ L12
def test_l12_intent_strategy_key_fix(monkeypatch):
    from organs.brain.PulseCortex import PulseCortex
    c = object.__new__(PulseCortex)
    monkeypatch.setattr(config, "M49471_INTENT_STRATEGY_KEY_FIX", False)
    monkeypatch.setattr(config, "ENABLE_M49429_CORTEX_INTENT_MAP_V2", False)
    monkeypatch.setattr(config, "CORTEX_INTENT_MAP_V2", False)
    old = c._cort_select_intent_strategy("身份")
    assert "key" not in old

    monkeypatch.setattr(config, "M49471_INTENT_STRATEGY_KEY_FIX", True)
    coarse = c._cort_select_intent_strategy("身份")
    assert coarse["key"] == "身份确认"
    assert coarse["category"] == "knowledge_retrieve"
    assert coarse["name"] == "知识检索策略"
    # 26 细键全部有确定类别（不落 rule_reason 默认）
    tgt = c._CORTEX_INTENT_STRATEGY_DEFAULT_V2
    assert len(tgt) >= 26
    for k in tgt:
        r = c._cort_select_intent_strategy(k)
        assert r["category"] == tgt[k], (k, r)
        assert r["key"] == k
        assert r["name"] == r["category"] or r["name"]
    unm = c._cort_select_intent_strategy("不存在的意图XYZ")
    assert unm["category"] == "unmapped"
    assert unm["name"] == "unmapped:不存在的意图XYZ"
    assert unm["intent"] == "不存在的意图XYZ"


# ================================================================ L13
def _lesson(content, li, lm, paths=None, **kw):
    d = {"content": content, "local": {"intent": li, "paths": ["/知识"]},
         "llm": {"intent": lm, "paths": paths if paths is not None else ["/技术/编程"]}}
    d.update(kw)
    return d


def test_l13_qica_map_audit_dry_run_apply_revoke(tmp_path, monkeypatch):
    audit_path = str(tmp_path / "map_audit.json")
    monkeypatch.setattr(config, "M49471_QICA_MAP_AUDIT", True)
    monkeypatch.setattr(config, "M49471_QICA_MAP_APPLY", False)
    q = QICA()
    q._m49471_map_audit_path = audit_path
    q._domain_knowledge = {}

    lessons = [
        _lesson("这是一个普通问候句子", "一般对话", "一般对话", paths=[]),
        _lesson("数据库索引慢查询排查方法", "一般对话", "技术推理", feedback="用户纠正"),
        {"content": "什么是", "local": {"intent": "A", "paths": []},
         "llm": {"intent": "B", "paths": ["/知识"]}, "correction": True},
    ]
    n = q.feedback_lessons(lessons)
    assert n == 0
    assert q._domain_knowledge == {}
    rows = q.get_map_audit()
    assert len(rows) == 3
    assert rows[0]["decision"] == "reject"
    assert rows[0]["reason"] == "semantic_consistent_no_correction"
    assert rows[1]["decision"] == "dry_run_candidate"
    assert rows[1]["reason"] == "dry_run" and rows[1]["concepts"]
    assert rows[2]["decision"] == "reject"
    assert rows[2]["reason"] == "no_valid_concept"
    st = q.get_map_audit_stats()
    assert st["rejected_no_signal"] >= 1 and st["accepted"] >= 1 and st["applied"] == 0
    assert os.path.isfile(audit_path)

    # APPLY=True 才写入，且可撤销恢复
    monkeypatch.setattr(config, "M49471_QICA_MAP_APPLY", True)
    q2 = QICA()
    q2._m49471_map_audit_path = audit_path
    q2._domain_knowledge = {}
    lesson = _lesson("缓存穿透防护方案", "一般对话", "技术推理", feedback="用户纠正")
    assert q2.feedback_lessons([lesson]) >= 1
    applied_rows = [r for r in q2.get_map_audit() if r.get("decision") == "applied"]
    assert applied_rows and applied_rows[-1]["audit_id"].startswith("m49471map-")
    aid = applied_rows[-1]["audit_id"]
    assert q2._domain_knowledge
    new_keys = [k for k in q2._domain_knowledge]
    # 幂等：同补丁重复提交不重复应用
    assert q2.feedback_lessons([lesson]) == 0
    dup = [r for r in q2.get_map_audit() if r.get("decision") == "duplicate_skipped"]
    assert dup
    assert q2.revoke_map(aid) is True
    assert q2._domain_knowledge == {}
    assert q2.revoke_map(aid) is False
    assert q2.get_map_audit_stats().get("revoked", 0) >= 1
    del new_keys


# ================================================================ P1-4 补正
def test_l13_concepts_complete_words_and_strict_signal():
    from nucleus.qica.QICA import QICA
    cs = QICA._m49471_extract_map_concepts("我让你查的是变压器的工作原理和安装规范")
    assert cs
    assert all(len(c) >= 2 for c in cs)
    assert all(c not in ("我让你查", "的是变压", "器的工作") for c in cs)
    assert "变压器" in cs
    # 冲突 + 仅 reason：拒绝
    local = {"intent": "一般对话", "paths": ["/知识"]}
    llm = {"intent": "技术推理", "paths": ["/技术/编程"]}
    assert QICA._m49471_lesson_correction_signal(
        {"content": "x", "reason": "模型认为应改技术"}, local, llm) is False
    assert QICA._m49471_lesson_correction_signal(
        {"content": "x", "evidence": "空泛说明"}, local, llm) is False
    # 有显式纠正/失败反馈：接受
    assert QICA._m49471_lesson_correction_signal(
        {"content": "x", "user_feedback": "用户纠正：应走技术"}, local, llm) is True
    assert QICA._m49471_lesson_correction_signal(
        {"content": "x", "error": "ValueError: boom"}, local, llm) is True
    assert QICA._m49471_lesson_correction_signal(
        {"content": "x", "correction": True}, local, llm) is True
