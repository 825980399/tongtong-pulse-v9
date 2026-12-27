# -*- coding: utf-8 -*-
"""493.453 A170-P3/P4：身份/元认知/澄清/证据整形（默认关）。"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus.a170_guards import (
    is_speaker_identity, speaker_identity_answer, is_own_name_query,
    own_name_honest_answer, is_self_meta_target, is_clarify_followup,
    clarify_followup_answer, naturalize_evidence_summary,
)


class _Ctx:
    def __init__(self, q, *, user_name="小林", cid="cid-453", payload=None):
        self.question = q
        self.user_name = user_name
        self.correlation_id = cid
        self.payload = dict(payload or {})
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}


def _base_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._inference_count = 0
    iw._conversation_memory = []
    iw._m383_last_turn = None
    return iw


def test_t01_switch_defaults_and_pure_predicates():
    for _s in ("ENABLE_M49453_IDENTITY_SPEAKER", "ENABLE_M49453_META_SELF_ONLY",
               "ENABLE_M49453_CLARIFY_FOLLOWUP", "ENABLE_M49453_EVIDENCE_FORMAT_GUARD"):
        assert getattr(config, _s) is True
    assert is_speaker_identity("你知道现在在跟你说话的是谁吗？") is True
    assert is_speaker_identity("你知道我是谁吗") is True
    assert is_speaker_identity("谁是我的父亲") is False
    assert is_own_name_query("我叫什么名字") is True
    assert is_self_meta_target("我们公司去年利润是多少？") is False
    assert is_self_meta_target("你知道我们公司项目经理的手机号吗？") is False
    assert is_self_meta_target("你现在有几个器官？") is True
    assert is_clarify_followup("你刚才说的我没听明白，能再说一遍吗？") is True
    assert naturalize_evidence_summary("[设计文档·序言] 逻辑推理需要明确前提") == "逻辑推理需要明确前提"


def test_t02_identity_speaker_on_uses_user_name_not_father():
    iw = _base_iw()
    config.ENABLE_M49453_IDENTITY_SPEAKER = True
    try:
        r = iw._ir_assemble_knowledge_answer(
            _Ctx("你知道现在在跟你说话的是谁吗？", user_name="星轨"))
    finally:
        config.ENABLE_M49453_IDENTITY_SPEAKER = False
    assert r["status"] == "identity_speaker"
    assert "星轨" in r["answer"] and "父亲" not in r["answer"]


def test_t03_identity_speaker_on_placeholder_honest():
    iw = _base_iw()
    config.ENABLE_M49453_IDENTITY_SPEAKER = True
    try:
        for un in ("", "用户", "访客", "未知"):
            r = iw._ir_assemble_knowledge_answer(
                _Ctx("你知道现在在跟你说话的是谁吗？", user_name=un))
            assert r["status"] == "identity_speaker"
            assert "没拿到你的名字" in r["answer"] and "父亲" not in r["answer"]
    finally:
        config.ENABLE_M49453_IDENTITY_SPEAKER = False


def test_t04_identity_own_name_on_honest_and_off_not_special():
    iw = _base_iw()
    config.ENABLE_M49453_IDENTITY_SPEAKER = True
    try:
        r = iw._ir_assemble_knowledge_answer(_Ctx("我叫什么名字"))
    finally:
        config.ENABLE_M49453_IDENTITY_SPEAKER = True
    assert r["status"] == "own_name_honest"
    assert "父亲" not in r["answer"]
    # 关态：显式关开关后不进入新分支，仍走旧检索链路
    iw2 = _base_iw()
    iw2._identity_lookup = lambda q: ""
    iw2._knowledge_retrieve = lambda q: ""
    iw2.node_pool = None
    iw2._is_answerable_value = lambda v: False
    iw2._get_confidence_hint = lambda q: "moderate"
    iw2._cache_inference = lambda *a, **k: None
    iw2._trace_inference = lambda *a, **k: None
    iw2._enhance_answer = lambda answer, **k: answer
    iw2._detect_knowledge_boundary_and_inquire = lambda **k: None
    iw2._fallback_answer = lambda q: "旧兜底"
    config.ENABLE_M49453_IDENTITY_SPEAKER = False
    try:
        r2 = iw2._ir_assemble_knowledge_answer(_Ctx("你知道现在在跟你说话的是谁吗？", user_name="星轨"))
    finally:
        config.ENABLE_M49453_IDENTITY_SPEAKER = True
    assert not (isinstance(r2, dict) and r2.get("status") == "identity_speaker")


def test_t05_meta_self_only_on_external_blocked_honest_and_self_allowed():
    iw = _base_iw()
    iw._generate_self_awareness_snapshot = lambda: {
        "identity": {"name": "曈曈", "version": "v9.5", "organ_count": 71},
        "knowledge": {"total_nodes": 10},
    }
    config.ENABLE_M49453_META_SELF_ONLY = True
    try:
        # ★493.458 N1：非元认知问句返回 None（不再走外部实体兜底）；此处用命中 _meta_patterns 的外部实体题验证原意
        ans = iw._execute_meta_cognitive_report("我们公司的运行报告怎么样？")
        ans2 = iw._execute_meta_cognitive_report("我们公司的自检结果怎么样？")
        ok = iw._execute_meta_cognitive_report("你现在系统状态怎么样？")
    finally:
        config.ENABLE_M49453_META_SELF_ONLY = True
    assert ans == "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。"
    assert ans2 == ans
    assert "我是曈曈" in ok and "71" in ok and "identity:" not in ok and "organ_count" not in ok


def test_t06_meta_self_only_off_old_stats_output():
    iw = _base_iw()
    iw._generate_self_awareness_snapshot = lambda: {
        "identity": {"name": "曈曈", "version": "v9.5", "organ_count": 71},
        "knowledge": {"total_nodes": 10},
    }
    config.ENABLE_M49453_META_SELF_ONLY = False
    try:
        ans = iw._execute_meta_cognitive_report("我们公司去年利润是多少？")
    finally:
        config.ENABLE_M49453_META_SELF_ONLY = True
    assert "我是曈曈" in ans and "71" in ans and "identity:" not in ans and "organ_count=" not in ans


def test_t07_meta_detector_on_external_blocks_and_emits():
    iw = _base_iw()
    config.ENABLE_M49453_META_SELF_ONLY = True
    try:
        # ★493.457：外部实体元认知题须先命中 _meta_patterns（“运行报告”）才走自述门禁兜底
        r = iw._detect_meta_cognitive_report(_Ctx("我们公司的运行报告怎么样？"))
    finally:
        config.ENABLE_M49453_META_SELF_ONLY = True
    assert r and r["status"] == "meta_self_only_blocked"
    assert "没有可靠的知识" in r["answer"]
    assert iw.emits and iw.emits[-1][1].get("method") == "meta_self_only_blocked"
    assert "identity:" not in str(iw.emits[-1][1].get("answer"))


def test_t08_clarify_followup_on_core_with_and_without_prev():
    iw = _base_iw()
    iw._m49440_search_frame_goal = lambda *a, **k: ""
    config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    try:
        iw._conversation_memory = [{"question": "上一问", "answer": "上一轮的完整回答要点内容",
                                    "session_id": "sess-8"}]
        _ctx8 = _Ctx("你刚才说的我没听明白，能再说一遍吗？", payload={"session_id": "sess-8"})
        r = iw._m456_request_core(_ctx8, {})
        assert r["status"] == "clarify_followup"
        assert "上一轮的完整回答要点内容" in r["answer"]
        assert "新增了" not in r["answer"] and len(r["answer"]) <= 200
        iw._conversation_memory = []
        iw._m383_last_turn = None
        r2 = iw._m456_request_core(_ctx8, {})
        assert r2["status"] == "clarify_followup"
        assert "我没找到上一轮的内容" in r2["answer"]
        assert "当前会话" in r2["answer"]
    finally:
        config.ENABLE_M49453_CLARIFY_FOLLOWUP = True


def test_t09_clarify_contemplative_guard_on_and_off_old_template():
    class _Node:
        def __init__(self):
            self.value = "知识节点内容用于统计新增知识摘要输出测试"
            self.created_at = time.time() - 5
            self.human_read = "知识要点一"
            self.keywords = ["知识"]
    class _Pool:
        def __init__(self):
            self.calls = []
        def query(self, **kw):
            self.calls.append(kw)
            return [_Node()]
    iw = _base_iw()
    iw.node_pool = _Pool()
    iw._is_answerable_value = lambda v: True
    iw._read_life_state_for_answer = lambda: None
    iw._identity_answer = lambda: None
    iw._fallback_answer = lambda q: "旧兜底"
    iw._meta_dialog_answer = lambda q: None
    iw._knowledge_retrieve = lambda q: None
    config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    try:
        iw._m49453_current_session = "sess-9"
        iw._conversation_memory = [{"answer": "上一轮要点内容", "session_id": "sess-9"}]
        ans_on = iw._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
        assert "上一轮要点内容" in ans_on and "新增了" not in ans_on
    finally:
        config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    config.ENABLE_M49453_CLARIFY_FOLLOWUP = False
    try:
        ans_off = iw._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
    finally:
        config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    assert "新增了" in ans_off and "知识点" in ans_off


class _Pool:
    def __init__(self, nodes):
        self.nodes = nodes
    def query(self, **kw):
        return list(self.nodes)


def _ev_node(nid, path, value):
    return SimpleNamespace(node_id=nid, space_path=path, value=value, keywords=[])


def _mk_ev_iw(nodes):
    iw = _base_iw()
    iw.node_pool = _Pool(nodes)
    iw._last_deep_think_partial = None
    iw._deep_think_total_budget = 40.0
    iw._deep_think_max_rounds = 3
    iw._deep_think_timeout = 45.0
    iw._clean_inference_output = lambda s, method=None: s
    return iw


def test_t10_evidence_guard_on_natural_points_no_internal_markers():
    nodes = [
        _ev_node("node-1", "/自我/架构/规则1", "逻辑推理需要明确前提与边界条件，结论才可核对"),
        _ev_node("node-2", "/自我/架构/规则2", "如果所有A都是B，则A属于B是有效推理"),
    ]
    iw = _mk_ev_iw(nodes)
    config.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    try:
        ans = iw._deep_think_evidence_path("如何做逻辑推理？")
    finally:
        config.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    assert "从我的知识里找到的要点" in ans
    assert "以上只基于本地知识库，没检索到的我不确定" in ans
    for bad in ("[局部证据整理]", "路径：/", "节点：node:", "摘要：[设计文档·"):
        assert bad not in ans


def test_t11_evidence_guard_on_no_evidence_honest_fallback():
    iw = _mk_ev_iw([])
    config.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    try:
        ans = iw._deep_think_evidence_path("没有证据的问题")
    finally:
        config.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    assert ans == "这个问题我目前还没有足够可靠的依据来回答，不想编一个给你。"
    assert "[局部证据整理]" not in ans


def test_t12_evidence_guard_off_keeps_old_internal_format():
    nodes = [_ev_node("node-9", "/自我/架构/规则9", "旧格式证据内容用于回归验证")]
    iw = _mk_ev_iw(nodes)
    config.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = False
    try:
        ans = iw._deep_think_evidence_path("旧格式问题")
    finally:
        config.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    assert "[局部证据整理]" in ans and "/自我/架构/规则9" in ans and "node-9" in ans


def test_t13_clarify_core_session_isolation_cross_and_same():
    iw = _base_iw()
    iw._m49440_search_frame_goal = lambda *a, **k: ""
    iw._conversation_memory = [
        {"question": "A 问", "answer": "A 会话的秘密回答", "session_id": "A"},
        {"question": "B 问", "answer": "B 会话自己的回答", "session_id": "B"},
    ]
    iw._m383_last_turn = {"question": "A 问", "answer": "A 会话的秘密回答", "session_id": "A"}
    config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    try:
        r_b = iw._m456_request_core(
            _Ctx("你刚才说的我没听明白，能再说一遍吗？", payload={"session_id": "B"}), {})
        r_empty = iw._m456_request_core(
            _Ctx("你刚才说的我没听明白，能再说一遍吗？", payload={}), {})
        r_a = iw._m456_request_core(
            _Ctx("你刚才说的我没听明白，能再说一遍吗？", payload={"session_id": "A"}), {})
    finally:
        config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    assert r_b["status"] == "clarify_followup"
    assert "B 会话自己的回答" in r_b["answer"]
    assert "A 会话的秘密回答" not in r_b["answer"]
    assert "A 会话的秘密回答" not in r_empty["answer"]
    assert "当前会话" in r_empty["answer"]
    assert "session_id" not in r_empty["answer"]
    assert "A 会话的秘密回答" in r_a["answer"]


def test_t14_clarify_contemplative_session_isolation_and_empty_honest():
    class _Pool:
        def query(self, **kw):
            return []
    iw = _base_iw()
    iw.node_pool = _Pool()
    iw._is_answerable_value = lambda v: True
    iw._conversation_memory = [{"answer": "A 会话秘密", "session_id": "A"}]
    iw._m383_last_turn = {"answer": "A 会话秘密", "session_id": "A"}
    config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    try:
        iw._m49453_current_session = "B"
        ans_b = iw._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
        iw._m49453_current_session = ""
        ans_empty = iw._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
        iw._m49453_current_session = "A"
        ans_a = iw._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
    finally:
        config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    assert "A 会话秘密" not in ans_b and "当前会话" in ans_b
    assert "A 会话秘密" not in ans_empty and "当前会话" in ans_empty
    assert "A 会话秘密" in ans_a
