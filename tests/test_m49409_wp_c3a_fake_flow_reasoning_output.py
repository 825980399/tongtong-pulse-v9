# -*- coding: utf-8 -*-
"""493.409 WP-C3A：_deep_think 证据化 + 场景3诚实验证 + 回避词不补救 + _integrate_answers 弃用。"""
from __future__ import annotations

import inspect
import os
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config
from nucleus.const import Event, InferenceEvent, LungEvent, MouthEvent


@pytest.fixture(autouse=True)
def _m49409_pin_switch_off(monkeypatch):
    """★493.455：本旧测断言开态前的 [局部证据整理] 旧格式，显式固定开关关态。"""
    monkeypatch.setattr(config, "ENABLE_M49453_EVIDENCE_FORMAT_GUARD", False, raising=False)
from organs.brain.PulseCortex import PulseCortex
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.body.PulseLung import PulseLung

_BANNED_DEEP = ("递进式", "广度思考", "前提追问", "深层假设追问",
                "第一层", "第二层", "第三层", "最深层追问")
_FALLBACK_DEEP = ("我在本地知识库中没有检索到与该问题直接相关的证据，"
                  "当前无法给出有依据的结论（无真实检索结果）。")


# ================================================================ TC1
def _mk_iw(node_pool=None):
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = node_pool
    iw._log = lambda *a, **k: None
    iw._last_deep_think_partial = None
    iw._deep_think_total_budget = 40.0
    iw._deep_think_max_rounds = 3
    iw._deep_think_timeout = 45.0
    return iw


class _Pool:
    def __init__(self, nodes):
        self.nodes = nodes
        self.calls = []
    def query(self, **kw):
        self.calls.append(dict(kw))
        return list(self.nodes)


def _node(nid, path, value, keywords=None):
    return SimpleNamespace(node_id=nid, space_path=path, value=value,
                           keywords=keywords or [])


def test_tc1_deep_think_evidence_grounded():
    nodes = [
        _node("node-1", "/自我/架构/规则1",
              "逻辑推理需要明确前提与边界条件，结论才可核对", ["逻辑", "推理"]),
        _node("node-2", "/自我/架构/规则2",
              "如果所有A都是B，则A属于B是有效推理", ["推理"]),
    ]
    pool = _Pool(nodes)
    iw = _mk_iw(pool)
    # 新路径禁止模板/启发式句冒充步骤
    for _attr in ("_generate_essence_inquiry", "_generate_alternative_perspective",
                  "_attempt_framework_transfer"):
        setattr(iw, _attr,
                lambda *a, _n=_attr, **k: (_ for _ in ()).throw(
                    AssertionError("template called: " + _n)))
    q = "如果所有A都是B，这算逻辑推理吗？"
    ans = iw._deep_think(q, max_rounds=3, deadline=time.time() + 300)
    assert ans and "[局部证据整理]" in ans
    assert "/自我/架构/规则1" in ans and "node-1" in ans
    assert "逻辑推理需要明确前提与边界条件" in ans
    assert "仅基于以上本地知识库检索证据整理，未检索到的部分我不确定" in ans
    assert ans.index("/自我/架构/规则1") < ans.index("/自我/架构/规则2")
    for _w in _BANNED_DEEP:
        assert _w not in ans, _w
    assert iw._last_deep_think_meta == {
        "status": "evidence_grounded", "evidence_count": 2, "uncertainty": ""}
    partial = iw.get_partial_deep_answer(q)
    assert partial and partial["rounds"] >= 1 and partial["answer"] == ans
    # 沿用真实 node_pool.query（L3/L2 + space_path_prefix）
    assert any(c.get("evol_level") == "L3" and c.get("space_path_prefix") == "/自我"
               for c in pool.calls)
    assert any(c.get("evol_level") == "L2" for c in pool.calls)


def test_tc1_deep_think_no_evidence_and_invalid_nodes():
    q = "请解释一个没有检索结果的问题"
    for pool in (None, _Pool([]), _Pool([
        _node("bad-empty", "/自我/空", ""),
        _node("bad-short", "/自我/短", "太短"),
        _node("bad-mark1", "/自我/标记1", "[设计文档·这是内部标记节点内容]"),
        _node("bad-mark2", "/自我/标记2", "[代码链路·这是代码链路标记节点]"),
        _node("bad-mark3", "/自我/标记3", "[自我理解·代码·内部标记节点]"),
    ])):
        iw = _mk_iw(pool)
        for _attr in ("_generate_essence_inquiry", "_generate_alternative_perspective",
                      "_attempt_framework_transfer"):
            setattr(iw, _attr,
                    lambda *a, _n=_attr, **k: (_ for _ in ()).throw(
                        AssertionError("template called: " + _n)))
        ans = iw._deep_think(q, max_rounds=3, deadline=time.time() + 300)
        assert ans == _FALLBACK_DEEP
        assert "无真实检索结果" in ans
        for _w in _BANNED_DEEP:
            assert _w not in ans, _w
        assert iw._last_deep_think_meta == {
            "status": "local_template_fallback", "evidence_count": 0,
            "uncertainty": "无真实检索结果"}
        partial = iw.get_partial_deep_answer(q)
        assert partial and partial["rounds"] == 1
        assert isinstance(partial, dict) and partial["answer"] == ans
        # 不伪造步骤/不编造节点路径
        assert "/自我/" not in ans and "random.choice" not in ans


def test_tc1_deep_think_expired_deadline_nonempty_and_no_banned():
    pool = _Pool([
        _node("n1", "/自我/架构/规则1", "真实检索证据内容较长用于验证", ["逻辑"]),
        _node("n2", "/自我/架构/规则2", "第二条真实检索证据内容较长", ["推理"]),
    ])
    iw = _mk_iw(pool)
    ans = iw._deep_think("逻辑推理测试", max_rounds=3, deadline=time.time() - 1)
    assert ans
    for _w in _BANNED_DEEP:
        assert _w not in ans, _w
    partial = iw.get_partial_deep_answer("逻辑推理测试")
    assert partial and partial["rounds"] >= 1
    assert partial["rounds"] == 1, "预算已过期应只保留第一轮证据"
    # 无证据 + deadline 过期也不崩、不返回空
    iw2 = _mk_iw(None)
    ans2 = iw2._deep_think("逻辑推理测试", max_rounds=3, deadline=time.time() - 1)
    assert ans2 == _FALLBACK_DEEP
    assert iw2.get_partial_deep_answer("逻辑推理测试")["rounds"] == 1


def test_tc1_deep_think_kill_switch_restores_old_template(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_DEEP_THINK_NEW", False, raising=False)
    iw = _mk_iw(None)
    iw._generate_essence_inquiry = lambda q, c: "本质A"
    iw._generate_alternative_perspective = lambda q, c: "视角B"
    iw._attempt_framework_transfer = lambda q, c: {"insight": "框架C"}
    iw._deep_followup = lambda q, a, depth=2: "追问E%d" % depth
    iw._generate_deep_insight = lambda q, a: "洞察F"
    iw._clean_inference_output = lambda a, method="": a
    ans = iw._deep_think("测试旧模板问题", max_rounds=3, deadline=time.time() + 300)
    assert ans and any(tok in ans for tok in ("递进式", "广度思考", "第三层"))
    partial = iw.get_partial_deep_answer("测试旧模板问题")
    assert partial and partial["rounds"] == 3


# ================================================================ TC2
def test_tc2_scenario3_honest_and_scenario1_2_unchanged():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    logic_q = "如果所有A都是B，那么这是逻辑推理吗"
    logic_a = "这是关于逻辑推理的说明内容，长度足够进入验证分支。"
    res = iw._attempt_practical_verification(logic_q, logic_a)
    assert res == {"status": "not_verifiable", "reason": "该类问题无真演算路径"}
    assert "event_type" not in res and "payload" not in res
    src = inspect.getsource(PulseInnerWorld._attempt_practical_verification)
    assert "逻辑验证通过" not in src
    # 全文件不得再出现字面量
    _src_all = open(os.path.join(ROOT, "organs", "brain", "PulseInnerWorld.py"),
                    encoding="utf-8").read()
    assert "逻辑验证通过" not in _src_all

    code_q = "请写代码实现一个函数"
    code_a = "```python\ndef add(a, b):\n    return a + b\n```"
    r1 = iw._attempt_practical_verification(code_q, code_a)
    assert r1 and r1.get("event_type") == Event.MOTOR_EXECUTE
    assert r1["payload"]["language"] == "python" and "def add" in r1["payload"]["code"]

    calc_q = "计算 12+34 等于多少"
    calc_a = "12+34 = 46，所以结果是 46。"
    r2 = iw._attempt_practical_verification(calc_q, calc_a)
    assert r2 and r2.get("event_type") == Event.MOTOR_EXECUTE
    assert r2["payload"]["language"] == "python"


def test_tc2_caller_not_verifiable_no_emit_no_keyerror():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw.node_pool = None
    iw._inference_count = 0
    iw._active_search_correlation = {}
    iw._identity_lookup = lambda q: None
    iw._knowledge_retrieve = lambda q: (
        "如果所有A都是B，那么这是逻辑推理说明，内容足够长用于验证答案。")
    iw._is_answerable_value = lambda v: True
    iw._get_confidence_hint = lambda q: "high"
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._detect_knowledge_boundary_and_inquire = lambda **k: None
    iw._adapt_answer_depth = lambda a, *x: a
    iw._add_uncertainty_note = lambda a, *x: a
    iw._generate_feynman_explanation = lambda q, a: None
    iw._generate_essence_inquiry = lambda q, a: None
    iw._enhance_answer = lambda **k: k.get("answer", "")
    iw._generate_proactive_suggestion = lambda *a: None
    iw._trigger_emotional_memory = lambda *a: None
    iw._reflect_and_reinforce_knowledge = lambda *a: None
    iw._generate_alternative_perspective = lambda *a: None
    iw._attempt_framework_transfer = lambda *a: None
    emits = []
    iw._emit = lambda et, payload=None, **kw: emits.append((et, payload, kw))
    ctx = SimpleNamespace(
        question="如果所有A都是B，那么这是逻辑推理吗",
        user_name="小林", correlation_id="cid:logic", payload={"strategy_context": {}},
        _supplement_topic="", search_query="", guidance=None, contemplative_answer="",
        _question_complexity=0.3, _memory_context="", empathetic_note="",
        _reasoning_start_time=time.time())
    out = iw._ir_assemble_knowledge_answer(ctx)
    assert isinstance(out, dict) and out.get("status") == "knowledge_match"
    assert not any(
        isinstance(p, dict) and p.get("user_name") == "系统" for _, p, _ in emits)
    assert any(et == InferenceEvent.RESULT for et, _, _ in emits)


# ================================================================ TC3
class _CortexStubs:
    def __init__(self, monkeypatch):
        import nucleus.dialogue_process_trace as _dpt
        import nucleus.observation.output_quality as _oq
        import nucleus.LLMDependencyMetrics as _lm
        import nucleus.reasoning.ReasoningExperienceIndexer as _rei
        self.oq_calls = []
        self.broken = []
        self.broken_success = []
        monkeypatch.setattr(_dpt, "finish", lambda *a, **k: None)
        monkeypatch.setattr(_oq, "record",
                            lambda *a, **k: self.oq_calls.append((a, k)))
        monkeypatch.setattr(_lm, "record_remediation_entered_verification",
                            lambda *a, **k: None)
        monkeypatch.setattr(_lm, "record_remediation_blocked", lambda *a, **k: None)
        monkeypatch.setattr(_lm, "record_remediation_attempt", lambda *a, **k: None)
        self.rei = SimpleNamespace(
            record_failure_mode=lambda **k: self.broken.append(k),
            record_remediation_success=lambda *a, **k: self.broken_success.append((a, k)),
        )
        monkeypatch.setattr(_rei, "get_reasoning_experience_indexer", lambda: self.rei)


def _mk_low_rel_cortex(monkeypatch, cid="cid_493409_low", verify=None):
    _CortexStubs(monkeypatch)
    c = PulseCortex.__new__(PulseCortex)
    c._pending_inner_world = {
        cid: {"content": "你的胃是怎么消化食物的？", "user_name": "小林",
              "timestamp": time.time() - 1.0},
    }
    c._correction_retry_count = 0
    c._trajectory = SimpleNamespace(rows=[], record=lambda **k: c._trajectory.rows.append(k))
    c._vl_hub = SimpleNamespace(rows=[], record=lambda **k: c._vl_hub.rows.append(k))
    c._feedback_loop = None
    c._self_corrector = SimpleNamespace(
        should_correct=lambda v, retry: True,
        generate_correction=lambda verify, context=None, retry_count=0: {
            "correction_id": "c1", "strategy": "increase_top_k",
            "params": {"top_k": 30}, "reason": "低相关", "retry_count": 1})
    c._remediation_pending = set()
    c._remediation_lock_time = {}
    c._remediation_lock_meta = {}
    c._remediation_lock_extra = {}
    c._decision_count = 0
    c.logs = []
    c.emits = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._cleanup_expired_remediation_locks = lambda: None
    c._strategy_selector = None
    c._verify_output_relevance = verify or (lambda q, a, m: {
        "needs_verification": True, "relevance_score": 0.2, "reason": "low"})
    c._add_narrative_continuity = lambda answer, q: answer
    c._maybe_append_self_state = lambda answer, *a, **k: answer
    c.enhance_reply = lambda **k: k.get("answer", "")
    c._dialog_should_output = lambda cid_: True
    c._dialog_mark_output_done = lambda cid_: None
    c._m40_observe_self_awareness = lambda *a, **k: None
    c._b3_receipt_settle = lambda *a, **k: None
    c._get_guidance = lambda *a, **k: ""
    c._claim_select_model_emit = lambda *a, **k: True
    c._receipt_ledger_record = lambda *a, **k: None
    c._m458_note_delegate = lambda *a, **k: None
    c._emit = lambda et, payload=None, **kw: c.emits.append((et, payload, kw))
    return c, cid


def test_tc3_relevance_gate_real_verify_and_helper(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_RELEVANCE_GATE_REMEDIATION", False, raising=False)
    c = PulseCortex.__new__(PulseCortex)
    c._adaptive_relevance_threshold = 0.5
    c._log = lambda *a, **k: None
    # 事实性问题 + 诚实缺口：分数仍可低，但自检诚实通过、不补救
    r1 = c._verify_output_relevance(
        "什么是量子纠缠", "我不确定，暂时没有找到相关资料，这方面我还没有学到。", "rule")
    assert r1["relevance_score"] < 0.5
    assert r1["needs_verification"] is False
    assert r1["factual_question"] is True
    assert r1["relevance_low"] is True
    assert r1["local_selfcheck_failed"] is False
    assert r1["remediation_gate_open"] is False
    for _k in ("relevance_score", "needs_verification", "reason", "keyword_overlap",
               "question_words_count", "relevance_low", "factual_question",
               "local_selfcheck_failed", "remediation_gate_open"):
        assert _k in r1
    # 事实性问题 + 低重叠（非回避）：仍不触发补救（factual_question 条件阻断）
    r2 = c._verify_output_relevance("什么是量子纠缠", "苹果香蕉橘子葡萄西瓜", "rule")
    assert r2["factual_question"] is True and r2["needs_verification"] is False
    # 非事实性问题 + 非诚实缺口且 overlap=0：三条件同时满足 → needs_verification=True
    r3 = c._verify_output_relevance("帮我写一首诗", "今天天气晴朗适合散步", "rule")
    assert r3["relevance_low"] is True
    assert r3["factual_question"] is False
    assert r3["local_selfcheck_failed"] is True
    assert r3["needs_verification"] is True
    # 空输入分支补齐新字段且 needs_verification=False
    r4 = c._verify_output_relevance("", "", "rule")
    assert r4["needs_verification"] is False
    assert all(k in r4 for k in ("relevance_low", "factual_question",
                                 "local_selfcheck_failed", "remediation_gate_open")) 

    # 开关默认 False → _gate_relevance_remediation 恒 False；True 才放行
    assert c._gate_relevance_remediation({"needs_verification": True}) is False
    monkeypatch.setattr(config, "ENABLE_RELEVANCE_GATE_REMEDIATION", True, raising=False)
    assert c._gate_relevance_remediation({"needs_verification": True}) is True
    assert c._gate_relevance_remediation({"needs_verification": False}) is False
    r_old = c._verify_output_relevance(
        "什么是量子纠缠", "我不确定，暂时没有找到相关资料，这方面我还没有学到。", "rule")
    assert r_old["needs_verification"] is True
    assert r_old["remediation_gate_open"] is True


def test_tc3_on_inference_result_default_no_remediation_vs_legacy(monkeypatch):
    c, cid = _mk_low_rel_cortex(monkeypatch)
    monkeypatch.setattr(config, "ENABLE_RELEVANCE_GATE_REMEDIATION", False, raising=False)
    payload = {"correlation_id": cid, "answer": "胃负责消化，通过胃酸分解食物。",
               "method": "rule", "question": "你的胃是怎么消化食物的？", "user_name": "小林"}
    out = c._on_inference_result(payload)
    assert out.get("status") != "output_verification_failed"
    assert cid not in c._remediation_pending
    assert cid not in c._remediation_lock_time
    assert cid not in c._remediation_lock_meta
    assert not c._remediation_lock_extra
    assert not any(et == LungEvent.SELECT_MODEL for et, _, _ in c.emits)
    assert not any(isinstance(p, dict) and (
        p.get("is_remediation") is True or p.get("remediation_flag") is True)
        for _, p, _ in c.emits)
    speaks = [(p, kw) for et, p, kw in c.emits if et == MouthEvent.SPEAK]
    assert len(speaks) == 1
    sp, _kw = speaks[0]
    assert sp.get("source") == "inner_world"
    assert "output_relevance" in sp
    assert sp["output_relevance"].get("needs_verification") is True
    assert sp["output_relevance"].get("relevance_score") == 0.2
    assert any("仅记录相关性辅助信号，不触发补救" in m for m in c.logs)
    assert not [r for r in c._trajectory.rows
                if r.get("event_type") == "self_correction"]
    assert c._vl_hub.rows == []

    # 开关 True（旧逻辑回滚）：恢复输出锁、SELF_CORRECTOR、SELECT_MODEL 与失败返回
    c2, cid2 = _mk_low_rel_cortex(monkeypatch, cid="cid_493409_legacy")
    monkeypatch.setattr(config, "ENABLE_RELEVANCE_GATE_REMEDIATION", True, raising=False)
    payload2 = dict(payload, correlation_id=cid2)
    out2 = c2._on_inference_result(payload2)
    assert out2.get("status") == "output_verification_failed", out2
    assert cid2 in c2._remediation_pending
    assert cid2 in c2._remediation_lock_time
    assert c2._correction_retry_count == 1
    sel = [(p, kw) for et, p, kw in c2.emits if et == LungEvent.SELECT_MODEL]
    assert len(sel) == 1
    p_sel, _ = sel[0]
    assert p_sel.get("is_remediation") is True
    assert p_sel.get("remediation_flag") is True
    assert not any(et == MouthEvent.SPEAK for et, _, _ in c2.emits)


def test_tc3_integrate_answers_default_vs_legacy_and_callers(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_LEGACY_INTEGRATE_ANSWERS", False, raising=False)
    lung = PulseLung.__new__(PulseLung)
    logs = []
    lung._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    orig = "本地原始答案甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥" * 2
    llm = "LLM model reply completely unrelated English words" * 2
    assert lung._integrate_answers(orig, llm, "prompt") == orig
    assert lung._integrate_answers(orig, llm, "prompt") != llm
    assert "补充：" not in lung._integrate_answers(orig, llm, "prompt")
    assert any("已弃用" in m for m in logs)
    monkeypatch.setattr(config, "ENABLE_LEGACY_INTEGRATE_ANSWERS", True, raising=False)
    assert lung._integrate_answers(orig, llm, "prompt") == llm
    assert lung._integrate_answers("", "", "prompt") == ""

    # _m382_async_work：默认不调用 _integrate_answers；开关 True 恢复旧调用
    def _mk_worker():
        w = PulseLung.__new__(PulseLung)
        w._log = lambda *a, **k: None
        w._m49_mark_call_source = lambda *a, **k: None
        w._build_chat_prompt = lambda prompt, user, mem: prompt
        w._append_background_learning_requirement = lambda prompt, payload: prompt
        w._call_remote_api = lambda p, m, enable_thinking=False: "大模型回复内容足够长不相关"
        w._assess_remote_reply_quality = lambda reply, prompt: {
            "passed": True, "score": 4, "level": "high", "issues": []}
        w._verify_remote_reply_relevance = lambda p, a: True
        w.integrate_calls = []
        def _integ(o, r, p):
            w.integrate_calls.append((o, r, p))
            return "INTEGRATED:" + o[:4] + r[:4]
        w._integrate_answers = _integ
        return w

    entry = {
        "payload": {"is_remediation": True, "remediation_flag": True,
                    "original_answer": "本地原始答案内容足够超过十个字以上",
                    "is_dialogue": True},
        "prompt": "问题", "user_name": "小林", "model_name": "m",
        "is_dialogue": True, "is_background": False,
    }
    w = _mk_worker()
    monkeypatch.setattr(config, "ENABLE_LEGACY_INTEGRATE_ANSWERS", False, raising=False)
    r = w._m382_async_work(entry)
    assert r["status"] == "replied" and w.integrate_calls == []
    assert r["final_reply"] == "大模型回复内容足够长不相关"
    assert r["integration_note"] == ""
    w2 = _mk_worker()
    monkeypatch.setattr(config, "ENABLE_LEGACY_INTEGRATE_ANSWERS", True, raising=False)
    r2 = w2._m382_async_work(entry)
    assert len(w2.integrate_calls) == 1
    assert r2["final_reply"].startswith("INTEGRATED:")
    assert "已整合" in r2["integration_note"]

    # _on_select_model：默认不调用 _integrate_answers；开关 True 恢复旧调用
    def _mk_select():
        o = PulseLung.__new__(PulseLung)
        o.organ_name = "肺"
        o._log = lambda *a, **k: None
        o._selection_count = 0
        o._dialog_history = []
        o._call_success_count = 0
        o._current_task_is_background = False
        o._emit = lambda *a, **k: None
        o._is_duplicate_request = lambda *a, **k: False
        o._request_dedup = lambda: None
        o._m382_async_config = lambda: (False, 0.0)
        o._m49_mark_call_source = lambda *a, **k: None
        o._m49_dialogue_presumption_on = lambda: True
        o._get_local_models = lambda: []
        o._append_background_learning_requirement = lambda p, pl: p
        o._call_remote_api = lambda p, m, enable_thinking=False: "大模型回复内容足够长不相关"
        o._assess_remote_reply_quality = lambda r, p: {
            "passed": True, "score": 4, "level": "high", "issues": []}
        o._feedback_quality_result = lambda **k: None
        o._verify_remote_reply_relevance = lambda p, a: True
        o._m65_digest_adaptive_enabled = lambda: False
        o._m65_get_load_level = lambda: "light"
        o.append_dialog_turn = lambda *a, **k: None
        o.integrate_calls = []
        def _integ(o2, r, p):
            o.integrate_calls.append((o2, r, p))
            return "INTEGRATED:" + o2[:4] + r[:4]
        o._integrate_answers = _integ
        return o

    monkeypatch.setattr(config, "REMOTE_API_CONFIG", {
        "enabled": True, "api_key": "test-key",
        "default_model": "deepseek-v4-flash", "advanced_model": "deepseek-flash",
    }, raising=False)
    payload = {"prompt": "问题", "user_name": "小林", "correlation_id": "cid_select_409",
               "is_dialogue": True, "is_remediation": True, "remediation_flag": True,
               "original_answer": "本地原始答案内容足够超过十个字以上"}
    o = _mk_select()
    monkeypatch.setattr(config, "ENABLE_LEGACY_INTEGRATE_ANSWERS", False, raising=False)
    r3 = o._on_select_model(dict(payload))
    assert r3.get("status") == "replied"
    assert o.integrate_calls == []
    o2 = _mk_select()
    monkeypatch.setattr(config, "ENABLE_LEGACY_INTEGRATE_ANSWERS", True, raising=False)
    r4 = o2._on_select_model(dict(payload))
    assert r4.get("status") == "replied"
    assert len(o2.integrate_calls) == 1


# ================================================================ TC4
def test_tc4_defaults_and_existing_switches_unchanged():
    assert config.ENABLE_DEEP_THINK_NEW is True
    assert config.ENABLE_RELEVANCE_GATE_REMEDIATION is False
    assert config.ENABLE_LEGACY_INTEGRATE_ANSWERS is False
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.M458_HANDLER_LIVE_PCT == 0
    assert config.M458_HANDLER_LIVE_SCOPE == "self_report"
    for _k in ("ENABLE_M49401_SEMANTIC_FRAME", "ENABLE_M49401_DIALOGUE_STATE_VIEW",
               "ENABLE_M49401_REQUEST_ARBITRATOR", "ENABLE_M49401_PROPOSAL_CONSUME",
               "ENABLE_M49401_CAPABILITY_PLAN", "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST",
               "ENABLE_M49401_LEGS_LOG_QUERY"):
        assert getattr(config, _k) is False, _k
    assert config.M49401_PROPOSAL_CONSUME_PCT == 0
    assert config.ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME is False
    assert config.ENABLE_R0_PROPOSAL_SHADOW is True
