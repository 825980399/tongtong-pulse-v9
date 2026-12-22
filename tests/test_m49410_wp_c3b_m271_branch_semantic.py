# -*- coding: utf-8 -*-
"""493.410 WP-C3B：M271 本地优先 + 多分支视角 prompt/hallucination_risk + 语义仅提案/解析校验。"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config
from nucleus.const import InferenceEvent
from organs.brain import PulseAllAssistanceContract as C
from organs.brain import PulseSemanticComprehension as PSM
from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus.qica.IntentChannels import ALL_INTENTS


# ================================================================ M271 T1-T5
class _M271IW:
    pass


def _mk_iw(node_pool=None):
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = node_pool
    iw.logs = []
    iw.emits = []
    iw.gap_calls = []
    iw._log = lambda lvl, msg="", *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **kw: iw.emits.append((et, dict(payload or {}), kw))
    iw._enhance_answer = lambda **k: k.get("answer", "")
    iw._m269_record_gap = lambda q, reason: (iw.gap_calls.append((q, reason)) or "gap-id")
    iw._direct_to_lung_questions = set()
    iw._m271_build_delegate_brief = lambda *a, **k: (
        (_ for _ in ()).throw(AssertionError("旧 delegate brief 不得被新主链调用")))
    return iw


def _ctx271(question="技术架构是什么", cid="cid:271", user="小林", payload=None):
    return SimpleNamespace(
        question=question, correlation_id=cid, user_name=user,
        payload=payload if isinstance(payload, dict) else {"strategy_context": {}},
        _question_complexity=0.3, empathetic_note="", _memory_context={})


class _Pool271:
    def __init__(self, nodes):
        self.nodes = nodes
        self.calls = []
    def query(self, evol_level=None, limit=100, **kw):
        self.calls.append((evol_level, limit, kw))
        return list(self.nodes)


def _node271(nid, path, value, keywords, source="local"):
    return SimpleNamespace(node_id=nid, space_path=path, value=value,
                           keywords=keywords, source=source)


def test_t1_m271_local_first_guidance_and_node_pool():
    assert config.ENABLE_M271_LOCAL_FIRST is True
    iw = _mk_iw()
    ctx = _ctx271(question="技术架构是什么")
    out = iw._fallback_to_lung_model(
        ctx, guidance={"answer": "技术架构是系统各部分的组合方式与边界划分"})
    assert out["status"] == "m271_local_evidence", out
    assert "技术架构是系统各部分的组合方式与边界划分" in out["answer"]
    assert "根据我现有的本地知识" in out["answer"]
    res = [(et, p) for et, p, _ in iw.emits if et == InferenceEvent.RESULT]
    assert len(res) == 1
    p = res[0][1]
    assert p["method"] == "m271_local_evidence" and p["confidence"] == 0.4
    assert "field_correction_request" in p
    assert "delegate_prompt" not in p and "delegate_brief" not in p
    assert not any(p2.get("method") == "inference_fallback_to_lung" for _, p2, _ in iw.emits)
    req = iw._last_m271_field_request
    assert req["stage"] == "evidence_suggestion"
    assert req["target"] == "PulseInnerWorld._fallback_to_lung_model"
    assert req["whole_question_delegate"] is False
    assert req["external_unverified"] is True
    assert req["fields_for_correction"] == ["evidence_refs", "uncertainty"]
    assert req["evidence_refs"] and req["local_understanding"]
    assert any("字段数=2" in m and "是否整题外派=False" in m for m in iw.logs)

    # node_pool 真实命中有交集节点（无交集节点不得进入证据/答案）
    pool = _Pool271([
        _node271("n-hit", "/技术/架构/边界", "技术架构按职责与边界划分模块",
                 ["技术", "架构", "边界"]),
        _node271("n-no", "/杂项/天气", "今天天气晴朗适合散步", ["天气"]),
    ])
    iw2 = _mk_iw(node_pool=pool)
    ctx2 = _ctx271(question="技术架构如何划分边界")
    out2 = iw2._fallback_to_lung_model(ctx2, guidance={})
    assert out2["status"] == "m271_local_evidence"
    assert "技术架构按职责与边界划分模块" in out2["answer"]
    assert "今天天气晴朗适合散步" not in out2["answer"]
    und = iw2._last_m271_field_request
    assert any(r.get("node_id") == "n-hit" and r.get("path") == "/技术/架构/边界"
               for r in und["evidence_refs"])
    assert not any(r.get("node_id") == "n-no" for r in und["evidence_refs"])


def test_t2_m271_local_gap_honest_and_gap_recorded():
    for pool in (None, _Pool271([
            _node271("n-no", "/杂项/天气", "今天天气晴朗适合散步", ["天气"])])):
        iw = _mk_iw(node_pool=pool)
        ctx = _ctx271(question="火星土壤成分是什么")
        out = iw._fallback_to_lung_model(ctx, guidance={})
        assert out["status"] == "m271_local_evidence_gap", out
        ans = out["answer"]
        assert "本地没有找到足够证据" in ans
        assert "不把整题直接交给外脑" in ans
        assert "先记下这个缺口" in ans
        assert len(iw.gap_calls) == 1
        res = [(et, p) for et, p, _ in iw.emits if et == InferenceEvent.RESULT]
        assert len(res) == 1
        p = res[0][1]
        assert p["method"] == "m271_local_evidence_gap" and p["confidence"] == 0.2
        assert "field_correction_request" in p
        assert "delegate_prompt" not in p and "delegate_brief" not in p
        req = iw._last_m271_field_request
        assert req["whole_question_delegate"] is False
        assert req["fields_for_correction"] == ["evidence_refs", "uncertainty"]


def test_t3_m271_background_no_user_emit():
    iw = _mk_iw()
    ctx = _ctx271(question="技术架构是什么")
    out = iw._fallback_to_lung_model(
        ctx, guidance={"answer": "技术架构是系统各部分的组合方式与边界划分"},
        is_background=True)
    assert out == {"status": "m271_local_background_skipped", "answer": None}
    assert iw.emits == []
    assert iw._last_m271_field_request["stage"] == "evidence_suggestion"
    assert len(iw.gap_calls) == 1


def test_t4_m271_kill_switch_restores_legacy_brief_delegate(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M271_LOCAL_FIRST", False, raising=False)
    monkeypatch.setattr(config, "REMOTE_API_CONFIG", {
        "enabled": True, "api_key": "dummy-api-key-for-test"}, raising=False)
    import nucleus.mnemosyne.ReasoningExperience as _re271
    monkeypatch.setattr(_re271, "get_reasoning_experience",
                        lambda: SimpleNamespace(record=lambda *a, **k: None))
    iw = _mk_iw()
    brief = ("问句原文：技术架构是什么\n我的初步理解：" + "系统各部分组合方式与边界划分职责说明" * 4 +
             "\n我不确定的是：是否覆盖完整")
    iw._m271_build_delegate_brief = lambda ctx, local_candidate="", failed_reason="": brief
    iw._build_memory_context = lambda q, u, g=None: {"recent": "x"}
    ctx = _ctx271(question="技术架构是什么", cid="cid:271:legacy")
    out = iw._fallback_to_lung_model(ctx)
    assert out["status"] == "inference_fallback_to_lung", out
    res = [(et, p) for et, p, _ in iw.emits if et == InferenceEvent.RESULT]
    assert len(res) == 1
    p = res[0][1]
    assert p["method"] == "inference_fallback_to_lung"
    assert p["delegate_prompt"] == brief
    assert p["memory_context"]["delegate_brief"] == brief
    assert "技术架构是什么" in iw._direct_to_lung_questions


def test_t5_m271_deprecated_and_enhance_answer_switch(monkeypatch):
    for _fn in ("_m271_build_delegate_brief", "_m271_brief_quality",
                "_m271_rewrite_external", "_m271_self_check"):
        _doc = (getattr(PulseInnerWorld, _fn).__doc__ or "").lstrip()
        assert _doc.startswith("[DEPRECATED 493.410]"), (_fn, _doc[:60])

    def _mk_enh_iw():
        iw = PulseInnerWorld.__new__(PulseInnerWorld)
        iw._log = lambda *a, **k: None
        iw._calls = []
        iw._m271_rewrite_external = lambda a: (
            iw._calls.append("rewrite") or "已改写的外脑答案内容足够长用于输出")
        iw._m271_self_check = lambda q, a: (
            iw._calls.append("self_check") or {"verdict": "adopt"})
        iw._sanitize_internal_content = lambda a, q: a
        iw._verify_persona_output = lambda a, m: a
        iw._is_pure_inference_output = lambda m: False
        iw._get_current_emotion = lambda: ""
        iw.hormones = None
        iw._expression_enhancer = SimpleNamespace(enhance=lambda **k: k["answer"])
        return iw

    monkeypatch.setattr(config, "ENABLE_M271_LOCAL_FIRST", True, raising=False)
    iw = _mk_enh_iw()
    out = iw._enhance_answer("作为一个数字生命体，我会这样理解这个问题并给出完整回答。",
                             "问题", "rule", 0.3)
    assert out and iw._calls == []
    monkeypatch.setattr(config, "ENABLE_M271_LOCAL_FIRST", False, raising=False)
    iw2 = _mk_enh_iw()
    out2 = iw2._enhance_answer("作为一个数字生命体，我会这样理解这个问题并给出完整回答。",
                               "问题", "rule", 0.3)
    assert out2 and "rewrite" in iw2._calls and "self_check" in iw2._calls


# ================================================================ T6-T7 多分支
def _mk_branch_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._model_cache = {}
    iw._model_cache_max = 100
    iw._model_cache_ttl = 3600
    iw._m30_local_length_enabled = lambda: False
    iw._m30_local_length_hint = lambda q: ""
    return iw


def _amp_branch_capture(monkeypatch, iw):
    import organs.brain.PulseInnerWorld as PIWmod
    import nucleus.api_rate_limiter as ARL
    import nucleus.ssrf_guard as SG
    import nucleus.observability.lock_budget as LB
    box = {"payloads": []}
    iw._m31_branch_endpoint = lambda: (
        "https://fake.local/v1/chat", "sk-fake-test", "fake-model", "remote_config")
    monkeypatch.setattr(PIWmod, "_m4_count", lambda *a, **k: None)
    monkeypatch.setattr(ARL, "api_rate_limited",
                        lambda **k: contextlib.nullcontext())
    monkeypatch.setattr(ARL, "get_llm_call_config", lambda: {
        "timeout_by_purpose": {"inner_world_chat": 1.0},
        "enable_rate_limit": False})
    monkeypatch.setattr(ARL, "account_key_for", lambda k, u: "acc")
    monkeypatch.setattr(LB, "io_budget", lambda raw, *a: {
        "channel_permit_sec": 1.0, "http_sec": 1.0, "max_lock_hold_sec": 1.0})
    monkeypatch.setattr(LB, "slow_handler_verdict",
                        lambda ms: {"slow": False, "elapsed_ms": ms, "over_budget_ms": 0})
    def _fake_http(url, **kwargs):
        data = kwargs.get("data")
        if isinstance(data, (bytes, bytearray)):
            data = data.decode("utf-8")
        if isinstance(data, str):
            data = json.loads(data)
        box["payloads"].append(data)
        return True, {"choices": [{"message": {
            "content": "这是一条足够长的大模型生成分支内容用于测试返回结果"}}]}
    monkeypatch.setattr(SG, "safe_http_json", _fake_http)
    return box


def test_t6_branch_perspective_prompt_v2_and_rollback(monkeypatch):
    iw = _mk_branch_iw()
    cases = [
        ("请讲讲这个系统的历史起源与演变", "history"),
        ("这个系统的架构由哪些模块组成", "architecture"),
        ("这个接口的实现步骤和代码怎么写", "implementation"),
        ("这个方案有哪些风险和失败边界", "risk"),
        ("今天天气怎么样", "general"),
    ]
    for q, expect in cases:
        assert iw._classify_branch_perspective(q) == expect, (q, expect)
    # 问题优先：固定 branch 方向不得覆盖问题类型
    assert iw._classify_branch_perspective("这个系统的历史起源是什么", "风险评估", "风险") == "history"

    view_terms = {
        "history": ("时间脉络", "史实", "推测"),
        "architecture": ("组成", "职责", "边界"),
        "implementation": ("实现", "步骤", "接口参数"),
        "risk": ("风险", "失败条件", "边界", "规避"),
        "general": ("定义", "事实", "证据"),
    }
    qmap = {
        "history": "历史起源与演变",
        "architecture": "系统架构与组成",
        "implementation": "代码实现步骤",
        "risk": "风险与失败边界",
        "general": "一般概念问题",
    }
    for view, q in qmap.items():
        p = iw._build_branch_prompt_v2(q, "方向", "方向说明", "核心词", "风格", "长度要求")
        assert f"分析视角：{view}" in p or f"{view} 视角" in p
        for term in view_terms[view]:
            assert term in p, (view, term)
        for bad in ("53个器官", "九大系统", "世界最顶端"):
            assert bad not in p
        assert "如果问题是关于你自己的框架，只按你确实了解的内容回答，不了解就明确说不确定，不得硬套器官数量或自创架构细节" in p
        assert "用第一人称、中文、直接回答、不输出内部机制名" in p

    # 真驱 _generate_branch_with_model：默认 v2 prompt 无硬锚定，含视角说明
    box = _amp_branch_capture(monkeypatch, iw)
    out = iw._generate_branch_with_model("这个系统的架构如何设计", "架构分析", "按模块与职责分析")
    assert out and "大模型生成分支" in out
    content = box["payloads"][0]["messages"][1]["content"]
    assert "分析视角：architecture" in content
    assert "53个器官" not in content and "九大系统" not in content and "世界最顶端" not in content
    assert "职责" in content and "边界" in content

    # 回滚：ENABLE_BRANCH_PROMPT_V2=False 旧 prompt 保留 53/九大
    monkeypatch.setattr(config, "ENABLE_BRANCH_PROMPT_V2", False, raising=False)
    iw2 = _mk_branch_iw()
    box2 = _amp_branch_capture(monkeypatch, iw2)
    out2 = iw2._generate_branch_with_model("这个系统的架构如何设计", "架构分析", "按模块与职责分析")
    assert out2
    old_content = box2["payloads"][0]["messages"][1]["content"]
    assert "53个器官" in old_content and "九大系统" in old_content
    assert "世界最顶端" in old_content

    # _is_fallback 直接回答 prompt 不改
    monkeypatch.setattr(config, "ENABLE_BRANCH_PROMPT_V2", True, raising=False)
    iw3 = _mk_branch_iw()
    box3 = _amp_branch_capture(monkeypatch, iw3)
    out3 = iw3._generate_branch_with_model("这个系统的架构如何设计", "知识检索降级", "直接答")
    assert out3
    fb_content = box3["payloads"][0]["messages"][2 - 1]["content"]
    assert "请直接回答用户的问题" in fb_content
    assert "53个器官" not in fb_content and "九大系统" not in fb_content


def test_t7_hallucination_risk_rules_and_wiring():
    iw = _mk_branch_iw()
    r_high = iw._estimate_branch_hallucination_risk(
        "介绍一下量子计算", "这个系统由53个器官和九大系统构成，一定绝对完全正确必然如此")
    assert r_high["level"] == "high" and r_high["score"] >= 0.6
    assert set(r_high["reasons"]) >= {
        "fixed_organ_hard_anchor", "absolute_claims", "no_question_term_overlap"}
    r_self = iw._estimate_branch_hallucination_risk(
        "你的架构是什么", "我的架构由若干模块组成，这里提到53个器官的说法只是旧说法")
    assert r_self["level"] != "high"
    assert "fixed_organ_hard_anchor" not in r_self["reasons"]
    r_low = iw._estimate_branch_hallucination_risk(
        "什么是量子纠缠", "量子纠缠是量子力学中两个粒子状态关联的现象")
    assert r_low["level"] == "low" and r_low["score"] == 0.0
    r_empty = iw._estimate_branch_hallucination_risk("什么是量子纠缠", "")
    assert r_empty == {"level": "low", "score": 0.0, "reasons": []}
    r_abs1 = iw._estimate_branch_hallucination_risk(
        "什么是量子纠缠", "量子纠缠一定存在且可以验证")
    assert r_abs1["score"] < 0.3 and r_abs1["level"] == "low"
    assert "absolute_claims" not in r_abs1["reasons"]
    r_abs2 = iw._estimate_branch_hallucination_risk(
        "介绍一下量子计算", "量子计算绝对完全胜过经典计算")
    assert r_abs2["score"] == 0.3 and r_abs2["level"] == "medium"
    assert r_abs2["reasons"] == ["absolute_claims"]

    src = open(os.path.join(ROOT, "organs", "brain", "PulseInnerWorld.py"),
               encoding="utf-8").read()
    assert '"hallucination_risk": _hr,' in src
    assert '"hallucination_risk": _hr_step,' in src
    assert '_estimate_branch_hallucination_risk(question, _combined)' in src
    assert '_estimate_branch_hallucination_risk(question, _result or "")' in src


# ================================================================ T8-T11 语义
def _sem_semantic(local_intent="知识查询", local_method="knowledge_retrieve",
                  local_paths=None, local_conf=0.20, llm=None):
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s.emits = []
    s.logs = []
    s.override_calls = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: s.override_calls.append((a, k))
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {
        "intent_type": local_intent, "suggested_method": local_method,
        "knowledge_paths": list(local_paths or ["/知识"]), "channel": "fast",
        "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: local_conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    s.lung = SimpleNamespace(model_name="fake-semantic-model")
    return s


def _run_semantic(s):
    s.emits.clear()
    s.logs.clear()
    s._sample_counter = 0
    s._sample_count = 0
    r = s._on_semantic_classify({"content": "合成语义问题", "user_name": "小林",
                                 "correlation_id": f"cid-{time.time_ns()}"})
    p = [x[1] for x in s.emits if x[0] == PSM.QICAEvent.CLASSIFY_RESULT][-1]
    return r, p


def test_t8_semantic_default_proposal_only_no_override(monkeypatch):
    assert config.ENABLE_LLM_OVERRIDE_PROPOSAL is True
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_R0_PROPOSAL_SHADOW", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_METHOD_VALIDATION", True, raising=False)
    llm = {"intent": "概念解释", "confidence": 0.90,
           "method": "knowledge_retrieve", "paths": ["/技术"], }
    s = _sem_semantic(local_intent="知识查询", local_method="rule_reason",
                      local_paths=["/知识"], local_conf=0.20, llm=llm)
    orig_r0 = PSM._r0_build_shadow
    calls = {"n": 0}
    def _count_r0(*a, **k):
        calls["n"] += 1
        return orig_r0(*a, **k)
    monkeypatch.setattr(PSM, "_r0_build_shadow", _count_r0)
    r, p = _run_semantic(s)
    assert p["intent_type"] == "知识查询"
    assert p["suggested_method"] == "rule_reason"
    assert p["knowledge_paths"] == ["/知识"]
    assert p["confidence"] == 0.20
    assert p["qica_intent_raw_before_llm"] == "知识查询"
    assert p["llm_applied"] is False and p["llm_reject_reason"] == "R0_shadow_only"
    prop = p["llm_proposal"]
    assert isinstance(prop, dict) and set(prop) == set(C._FIXED_FIELDS)
    assert prop["external_unverified"] is True and prop["applied"] is False
    assert prop["reject_reason"] == "R0_shadow_only"
    assert s.override_calls == []
    assert calls["n"] == 1, "应复用 R0 影子构造，不得重复构造提案"
    assert any("仅提案不覆写主链" in m for m in s.logs)
    # 同 intent 且置信度更高也不得 bump confidence
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    llm_same = {"intent": "知识查询", "confidence": 0.99,
                "method": "knowledge_retrieve", "paths": ["/知识"]}
    s2 = _sem_semantic(local_intent="知识查询", local_method="knowledge_retrieve",
                       local_paths=["/知识"], local_conf=0.20, llm=llm_same)
    r2, p2 = _run_semantic(s2)
    assert p2["intent_type"] == "知识查询" and p2["confidence"] == 0.20
    assert s2.override_calls == []


def test_t9_semantic_kill_switch_restores_legacy_override(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", False, raising=False)
    llm = {"intent": "概念解释", "confidence": 0.90,
           "method": "knowledge_retrieve", "paths": ["/技术"]}
    s = _sem_semantic(local_intent="知识查询", local_method="rule_reason",
                      local_paths=["/知识"], local_conf=0.20, llm=llm)
    r, p = _run_semantic(s)
    assert p["intent_type"] == "概念解释" and p["confidence"] == 0.90
    assert p["suggested_method"] == "knowledge_retrieve"
    assert p["knowledge_paths"] == ["/技术"]
    assert len(s.override_calls) == 1
    # 同 intent 更高置信度旧逻辑仍 bump
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    llm_same = {"intent": "知识查询", "confidence": 0.88,
                "method": "knowledge_retrieve", "paths": ["/知识"]}
    s2 = _sem_semantic(local_intent="知识查询", local_method="knowledge_retrieve",
                       local_paths=["/知识"], local_conf=0.20, llm=llm_same)
    r2, p2 = _run_semantic(s2)
    assert p2["intent_type"] == "知识查询" and p2["confidence"] == 0.88
    assert s2.override_calls == []


def test_t10_wp_b_consume_path_still_applies(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR", True, raising=False)
    monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_PCT", 100, raising=False)
    llm = {"intent": "概念解释", "confidence": 0.90,
           "method": "knowledge_retrieve", "paths": ["/技术/电网"]}
    s = _sem_semantic(local_intent="知识查询", local_method="rule_reason",
                      local_paths=["/知识"], local_conf=0.20, llm=llm)
    r, p = _run_semantic(s)
    assert p["llm_applied"] is True, p
    assert p["proposal_consume_gate"] == "applied", p
    assert p["intent_type"] == "概念解释"
    assert p["suggested_method"] == "knowledge_retrieve"
    assert p["knowledge_paths"] == ["/技术/电网"]
    assert p["confidence"] == 0.90
    assert len(s.override_calls) == 1


def test_t11_parse_llm_response_validation_and_rollback(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_LLM_METHOD_VALIDATION", True, raising=False)
    ps = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    ps._log = lambda *a, **k: None

    def _reply(**over):
        data = {"intent": "知识查询", "method": "knowledge_retrieve",
                "paths": ["/知识"], "confidence": 0.5}
        data.update(over)
        return json.dumps(data, ensure_ascii=False)

    ok = ps._parse_llm_response(_reply(), "用户原文不应进日志")
    assert ok == {"intent": "知识查询", "method": "knowledge_retrieve",
                  "paths": ["/知识"], "confidence": 0.5}
    assert ps._parse_llm_response(_reply(paths=["/技术/电网", "/知识", "/自我/架构"]),
                                  "用户原文") == {
        "intent": "知识查询", "method": "knowledge_retrieve",
        "paths": ["/技术/电网", "/知识", "/自我/架构"], "confidence": 0.5}
    assert ps._parse_llm_response(_reply(confidence=0.0), "q")["confidence"] == 0.0
    assert ps._parse_llm_response(_reply(confidence=1.0), "q")["confidence"] == 1.0
    assert ps._parse_llm_response(_reply(paths=[]), "q")["paths"] == []

    bad_cases = [
        _reply(method="garbage_method_xyz"),
        _reply(method=""),
        _reply(method=None),
        _reply(paths="/知识"),
        _reply(paths={"a": 1}),
        _reply(paths=["/知识/a", "/知识/b", "/知识/c", "/知识/d"]),
        _reply(paths=["/不存在/x"]),
        _reply(paths=["/知识/../x"]),
        _reply(paths=["/知识//x"]),
        _reply(paths=["/知识" + "x" * 130]),
        _reply(paths=[123]),
        _reply(confidence=-0.1),
        _reply(confidence=1.1),
        _reply(confidence=float("nan")),
        _reply(confidence="0.5"),
        _reply(confidence=True),
    ]
    for _bad in bad_cases:
        assert ps._parse_llm_response(_bad, "用户原文") is None, _bad
    # 非 dict/空 intent
    assert ps._parse_llm_response('{"intent": "", "method": "knowledge_retrieve", "paths": [], "confidence": 0.5}', "q") is None
    assert ps._parse_llm_response('{"intent": "知识查询", "method": "knowledge_retrieve", "paths": [], "confidence": 0.5}', "q") is not None

    monkeypatch.setattr(config, "ENABLE_LLM_METHOD_VALIDATION", False, raising=False)
    legacy = ps._parse_llm_response(_reply(method="garbage_method_xyz"), "q")
    assert legacy and legacy["method"] == "garbage_method_xyz"
    legacy2 = ps._parse_llm_response(_reply(paths=["/不存在/x", "/知识/a",
                                                   "/知识/b", "/知识/c"]), "q")
    assert legacy2 and len(legacy2["paths"]) == 3


def test_tc_switches_defaults():
    assert config.ENABLE_M271_LOCAL_FIRST is True
    assert config.ENABLE_BRANCH_PROMPT_V2 is True
    assert config.ENABLE_LLM_OVERRIDE_PROPOSAL is True
    assert config.ENABLE_LLM_METHOD_VALIDATION is True
    for _k in ("ENABLE_M271_SELF_ANSWER", "ENABLE_M271_SELF_CHECK",
               "ENABLE_M271_DELEGATE_BRIEF", "ENABLE_M271_REWRITE",
               "ENABLE_M271_DRYRUN_DIALOGUE", "ENABLE_M271_LLM_SOURCE_GATE"):
        assert getattr(config, _k) is True, _k
    assert config.ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME is False
    assert config.ENABLE_R0_PROPOSAL_SHADOW is True
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.M458_HANDLER_LIVE_PCT == 0
    assert config.M458_HANDLER_LIVE_SCOPE == "self_report"
    for _k in ("ENABLE_M49401_SEMANTIC_FRAME", "ENABLE_M49401_DIALOGUE_STATE_VIEW",
               "ENABLE_M49401_REQUEST_ARBITRATOR", "ENABLE_M49401_PROPOSAL_CONSUME",
               "ENABLE_M49401_CAPABILITY_PLAN", "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST",
               "ENABLE_M49401_LEGS_LOG_QUERY"):
        assert getattr(config, _k) is False, _k
    assert config.ENABLE_DEEP_THINK_NEW is True
    assert config.ENABLE_RELEVANCE_GATE_REMEDIATION is False
    assert config.ENABLE_LEGACY_INTEGRATE_ANSWERS is False
