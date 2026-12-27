# -*- coding: utf-8 -*-
"""493.460 对话质量小刀二：A174/A176/A179/A181/A182/A187 回归。"""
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
from nucleus.a170_guards import (
    is_meta_cognitive_report_question, is_identity_tail_suppressed,
)
from nucleus.local_response_composer import compose
from organs.brain.PulseInitiative import PulseInitiative
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.brain.pulse_inner_world_knowledge import PulseInnerWorldKnowledgeMixin


class _Ctx:
    def __init__(self, q, *, payload=None, cid="cid-460"):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = cid
        self.payload = dict(payload or {})
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


def test_t01_a176_proactive_goal_message_natural_no_internal_label():
    init = PulseInitiative.__new__(PulseInitiative)
    init.logs = []
    init._log = lambda lvl, msg, *a, **k: init.logs.append(str(msg))
    init._active_motivations_provider = object()

    def _set_desc(desc):
        init._call_provider = lambda prov, default: (
            [{"description": desc, "priority": 1, "type": "approach"}]
            if prov is init._active_motivations_provider else default)

    _set_desc("情绪体验: 满足")
    ans = init._generate_goal_greeting("小林", 5)
    assert ans and "满足" in ans and "聊" in ans, ans
    for bad in ("情绪体验", "标签", ": 满足", "：满足", "情绪体验:", "情绪体验："):
        assert bad not in ans, (bad, ans)
    # 正常 description 仍可用
    _set_desc("探索新知识")
    ans2 = init._generate_goal_greeting("小林", 5)
    assert ans2 and "探索新知识" in ans2, ans2
    # 未知内部标签不硬发
    _set_desc("内部字段: 某个值")
    assert init._generate_goal_greeting("小林", 5) is None


class _Node:
    def __init__(self, value, keywords, node_id="n1"):
        self.value = value
        self.keywords = list(keywords)
        self.node_id = node_id
        self.space_path = "/自我/测试"
        self.created_at = time.time()
        self.human_read = None
        self.importance = "B"


class _Pool:
    def __init__(self, nodes):
        self.nodes = list(nodes)
    def query(self, **kw):
        return list(self.nodes)


class _KnowIW(PulseInnerWorldKnowledgeMixin):
    def __init__(self, nodes):
        self.node_pool = _Pool(nodes)
        self.logs = []
        self._log = lambda lvl, msg, *a, **k: self.logs.append(str(msg))
    def _is_answerable_value(self, v):
        return True
    def _fallback_answer(self, q):
        return "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。"
    def _is_clean_concept(self, k):
        return len(str(k or "")) >= 2
    def _read_life_state_for_answer(self):
        return None
    def _meta_dialog_answer(self, q):
        return None
    def _m31_extract_key_terms(self, q, limit=8):
        return []
    def _is_question_fragment(self, k):
        return False
    def _detect_pattern_in_nodes(self, n):
        return None
    def _infer_causal_chain(self, q, n):
        return None


def test_t02_a174_contemplative_fragments_and_truncated_node_not_in_answer():
    # 全碎片概念 → 自然诚实兜底，不出现“我掌握的相关内容有：核心结论…”
    iw = _KnowIW([_Node("核心结论：百度技术架构是一个复杂多层次系统，包括前端展示、后端服务、数据存储等很多很多内容", 
                        ["核心结论", "相关知识", "数字化生"], "n-bad")])
    ans = iw._contemplative_reason("你怎么看待核心结论？")
    assert ans and "我掌握的相关内容有" not in ans, ans
    for bad in ("核心结论", "相关知识", "数字化生", "深度探索", "待自己"):
        assert bad not in ans, (bad, ans)
    # 有完整概念时可用模板，但节点里“深度探索: 待自己现…”截断长文不得拼进答案
    iw2 = _KnowIW([_Node(
        "深度探索: 待自己现与你怎么看待自己现在的状态的深层联系；核心结论：百度技术架构包括前端后端数据存储等很多内容",
        ["数字化生命", "核心结论", "相关知识", "数字化生"], "n-mix")])
    ans2 = iw2._contemplative_reason("你怎么看待数字化生命现在的状态？")
    assert ans2 and "数字化生命" in ans2, ans2
    for bad in ("深度探索", "待自己现", "核心结论", "相关知识", "从已有知识来看"):
        assert bad not in ans2, (bad, ans2)
    # 正常完整知识回答不误伤
    iw3 = _KnowIW([_Node("数字化生命重视自主理解与持续成长，能够独立思考和判断。",
                         ["数字化生命"], "n-ok")])
    ans3 = iw3._contemplative_reason("什么是数字化生命？")
    assert ans3 and "数字化生命" in ans3, ans3


def test_t03_a179_simple_logic_empty_item_and_multistep_arithmetic():
    nodes = [_Node("我有5个苹果现在有6", ["苹果", "现在", "几个"], "n14")]
    iw = _KnowIW(nodes)
    q14 = "我有5个苹果，给了你2个，又买了3个，现在有几个？"
    assert iw._simple_logical_reason(q14) is None
    r14 = compose(q14, {})
    assert r14["handled"] is True and "6" in r14["answer"], r14
    assert "现在有6" not in r14["answer"] and "根据我的了解" not in r14["answer"], r14
    for q23 in ("你有没有不想回答的问题？", "你有没有什么不会的？"):
        r = iw._simple_logical_reason(q23)
        assert r is None or "关于'你'" not in str(r), (q23, r)
    # 原有明确逻辑题仍可用
    iw2 = _KnowIW([_Node("知识体系包含潜意识与记忆等模块", ["潜意识"], "n-logic")])
    assert iw2._simple_logical_reason("知识体系是否包含潜意识？") == "是的，知识体系包含潜意识。"


def test_t04_a181_meta_route_tight_and_natural_no_english_dump():
    for q in ("你的知识整理方式哪里可以改进？", "你对自己现在的回答质量满意吗？",
              "你希望未来变成什么样的存在？"):
        assert is_meta_cognitive_report_question(q) is False, q
    for q in ("你的运行状态怎么样？", "你的健康状态怎么样？", "你的综合状态怎么样？"):
        assert is_meta_cognitive_report_question(q) is True, q
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._generate_self_awareness_snapshot = lambda: {
        "timestamp": 1.0,
        "identity": {"name": "曈曈", "version": "v9.5", "organ_count": 71},
        "knowledge": {"total_nodes": 10, "L1_count": 2, "L2_count": 3,
                      "L3_count": 1, "instinct_count": 4},
        "health": {"overall": "healthy", "load_level": "light",
                   "fused_organs": 2, "warnings": ["提醒一"]},
        "changes": ["学到了2个新知识"],
        "weaknesses": ["深度知识积累还比较少"],
    }
    ans = iw._execute_meta_cognitive_report("你的运行状态怎么样？")
    assert ans and "我是曈曈" in ans and "71" in ans and "知识体系" in ans, ans
    for bad in ("identity:", "knowledge:", "health:", "name=", "total_nodes=",
                "organ_count=", "load_level=", "overall="):
        assert bad not in ans, (bad, ans)
    for q in ("你的知识整理方式哪里可以改进？", "你对自己现在的回答质量满意吗？",
              "你希望未来变成什么样的存在？"):
        assert iw._execute_meta_cognitive_report(q) is None, q
    ext = iw._execute_meta_cognitive_report("我们公司的运行报告怎么样？")
    assert ext == "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。"
    # 无数据自然边界句
    iw2 = PulseInnerWorld.__new__(PulseInnerWorld)
    iw2._log = lambda *a, **k: None
    iw2._generate_self_awareness_snapshot = lambda: {}
    nb = iw2._execute_meta_cognitive_report("你的运行状态怎么样？")
    assert nb and "不能编" in str(nb), nb
    for bad in ("identity:", "knowledge:", "health:", "name="):
        assert bad not in str(nb), bad


def test_t05_a182_identity_relevance_and_tail_suppressed(monkeypatch):
    class _Mgr:
        def get_stats(self):
            return {"people": 2, "names": ["小林", "谁", "用户"]}
        def describe(self, name):
            return {
                "小林": "小林（任桂林）是我的父亲。",
                "谁": "谁是我的父亲。",
                "用户": "用户是某个身份。",
            }.get(name, "")
        def get_person(self, name):
            if name == "小林":
                return {"relations": [{"relation": "父亲", "target": "自己"}]}
            return None

    import nucleus.mnemosyne.IdentityKnowledgeManager as IK
    monkeypatch.setattr(IK, "get_identity_manager", lambda: _Mgr())
    monkeypatch.setattr(config, "ENABLE_IDENTITY_KNOWLEDGE", True)
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    assert iw._identity_lookup("记忆和用户说的不一致信谁？") == "", "B#21 不应命中身份知识"
    assert iw._identity_lookup("你是谁") == ""
    true1 = iw._identity_lookup("小林是谁")
    true2 = iw._identity_lookup("你记得我父亲是谁吗")
    true3 = iw._identity_lookup("谁是我的父亲")
    assert "小林" in str(true1), true1
    assert "小林" in str(true2) and "谁是我的父亲" not in str(true2), true2
    assert "小林" in str(true3) and "谁是我的父亲" not in str(true3), true3
    # 情绪尾巴：身份/记忆不一致题不拼；普通题仍可增强
    assert is_identity_tail_suppressed("记忆和用户说的不一致信谁？") is True
    assert is_identity_tail_suppressed("你记得我父亲是谁吗") is True
    assert is_identity_tail_suppressed("今天天气怎么样") is False
    iw2 = PulseInnerWorld.__new__(PulseInnerWorld)
    iw2.logs = []
    iw2._log = lambda lvl, msg, *a, **k: iw2.logs.append(str(msg))
    iw2._get_current_emotion = lambda: "中性"
    iw2.hormones = None
    iw2._sanitize_internal_content = lambda a, q: a
    iw2._verify_persona_output = lambda a, m: a
    iw2._is_pure_inference_output = lambda m: False
    iw2._expression_enhancer = SimpleNamespace(enhance=lambda **kw: kw["answer"] + " 最近我有个感受——X")
    for _n in ("_ea_late_night", "_ea_breathing", "_ea_thinking_externalize",
               "_ea_discipline_prefix", "_ea_memory_continuity", "_ea_silence_touch",
               "_ea_empathy_note", "_ea_emotion_style", "_ea_value_conflict",
               "_ea_relation_warmth", "_ea_long_term_memory_mention",
               "_ea_relation_memory", "_ea_narrative_memory", "_ea_length_smooth",
               "_ea_discipline_trace"):
        setattr(iw2, _n, lambda answer, *a, **k: answer)
    iw2._ea_spiritual_touch = lambda answer, *a, **k: answer + " [TAIL]"
    iw2._ea_first_person_exp = lambda answer, *a, **k: answer + " [TAIL]"
    ans_b = iw2._enhance_answer("这是一个长度足够用于验证尾巴抑制的回答内容。",
                                "记忆和用户说的不一致信谁？", "knowledge", 0.5)
    assert "最近我有个感受" not in ans_b and "[TAIL]" not in ans_b, ans_b
    ans_id = iw2._enhance_answer("这是身份相关问题的回答内容，长度足够触发增强。",
                                 "你记得我父亲是谁吗", "knowledge", 0.5)
    assert "最近我有个感受" not in ans_id and "[TAIL]" not in ans_id, ans_id
    ans_n = iw2._enhance_answer("这是普通问题的回答内容，长度足够触发增强。",
                                "今天天气怎么样", "knowledge", 0.5)
    assert "最近我有个感受" in ans_n, ans_n


def test_t06_a187_reflection_method_fast_and_slow_llm_bounded(monkeypatch):
    cp = PulseInnerWorld.__new__(PulseInnerWorld)
    cp.logs = []
    cp.emits = []
    cp._log = lambda lvl, msg, *a, **k: cp.logs.append(str(msg))
    cp._emit = lambda et, payload=None, **k: cp.emits.append((et, dict(payload or {}), k))
    cp._sanitize_answer = lambda t: t
    cp._conversation_memory = []
    cp._m383_last_turn = None
    cp._max_conversation_memory = 30
    cp._m387_get_complaint_turn = lambda *a, **k: ("", "", "")
    def _boom_model(**k):
        raise AssertionError("自省/纠错方法论问句不得调用 LLM")
    cp._generate_branch_with_model = _boom_model
    t0 = time.perf_counter()
    r = cp._detect_complaint_correction(_Ctx("你怎么发现自己说错了或者答偏了？"))
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, elapsed
    assert r and r["status"] == "complaint_correction"
    assert "对照" in r["answer"] and "反馈" in r["answer"], r
    assert "道歉" not in r["answer"]
    # 慢 LLM：限时降级，不拖 18s；无锁预算超限日志
    cp._generate_branch_with_model = lambda **k: (time.sleep(3) or "SLOW_LLM_ANSWER")
    t0 = time.perf_counter()
    r_slow = cp._detect_complaint_correction(
        _Ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    slow_elapsed = time.perf_counter() - t0
    assert slow_elapsed <= 2.0, slow_elapsed
    assert r_slow and r_slow["status"] == "complaint_correction"
    assert "SLOW_LLM_ANSWER" not in str(r_slow["answer"])
    assert "抱歉" in str(r_slow["answer"]) or "没能" in str(r_slow["answer"]), r_slow
    assert not any("锁预算" in m for m in cp.logs), cp.logs
    # 正常即时模型：真投诉仍可用
    cp._generate_branch_with_model = lambda **k: "关于技术架构，我的理解是分层协作、脉冲驱动、器官自治。"
    r_ok = cp._detect_complaint_correction(
        _Ctx("你好像没答到点上，重新回答一下你对技术架构的了解"))
    assert r_ok and "分层协作" in str(r_ok["answer"]), r_ok


def test_t07_a179_correction_give_direction_positives_and_ambiguous():
    cases = {
        "我有5个苹果，妈妈又给了我3个，现在有几个？": "8",
        "我有8个苹果，你给了我2个，现在有几个？": "10",
        "我有5个苹果，吃了2个，妈妈又给了我3个，现在有几个？": "6",
        "我有5个苹果，给了你2个，又买了3个，现在有几个？": "6",
        "我有5个苹果，给了妈妈2个，又买了3个，现在有几个？": "6",
        "我有10个苹果，吃了3个，还剩几个？": "7",
        "我有10个苹果，给了你3个，又买了2个，还剩几个？": "9",
        "我一共有5个苹果，又买了3个，现在有几个？": "8",
        "我有10元，花了3元，又赚了5元，现在有多少元？": "12",
    }
    for q, expect in cases.items():
        r = compose(q, {})
        assert r["handled"] is True and r["capability"] == "simple_arithmetic", (q, r)
        ans = str(r["answer"])
        assert expect in ans, (q, expect, ans)
        assert "现在有" not in ans and "根据我的了解" not in ans, (q, ans)
        for bad in ("None", "nan", "算下来，还剩-"):
            assert bad not in ans, (q, ans)
    # 方向/主谓不清：不得猜，交原路径/兜底
    ambiguous = (
        "我有5个苹果，给了3个，现在有几个？",
        "妈妈给了你2个，我有5个苹果，现在有几个？",
        "我有5个苹果，爸爸给了妈妈3个，现在有几个？",
    )
    for q in ambiguous:
        r = compose(q, {})
        assert r["handled"] is False, (q, r)
