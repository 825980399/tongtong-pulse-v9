# -*- coding: utf-8 -*-
"""493.457 不停框：元认知门禁越界紧急补正 + 内容任务防泄露（端到端回归）。"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.a170_guards import (
    M49456_ARCH_ANSWER, M49457_CONTENT_TASK_HONEST, M49457_HONEST_FALLBACK,
    is_content_task_request, is_system_architecture_question,
)
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Ctx:
    def __init__(self, q, intent="一般对话", *, cid="cid-457"):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = cid
        self.payload = {"strategy_context": {"qica_intent_type": intent}}
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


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


_DET_NAMES = (
    "_detect_simple_query_local", "_detect_complaint_correction", "_detect_pure_emotion",
    "_detect_force_deep_think", "_detect_multi_step_task", "_detect_multi_branch_think",
    "_detect_branch_expand_request", "_detect_health_check", "_detect_deep_review_report",
    "_detect_long_term_evolution", "_detect_rule_reason", "_detect_experience_route",
    "_detect_conflict_exclusive", "_detect_file_analysis", "_detect_code_call_chain",
    "_detect_simple_logic", "_detect_composite_logic", "_detect_symbolic_reason",
    "_detect_cognitive_operator",
)


@pytest.fixture
def _quiet_runtime(monkeypatch):
    monkeypatch.setattr("organs.brain.PulseInnerWorld.record_local_inference",
                        lambda *a, **k: None, raising=False)
    _fake = SimpleNamespace(
        feedback_if_correction=lambda *a, **k: None,
        mark_local_inference=lambda *a, **k: None,
        feedback_local_inference=lambda *a, **k: None,
    )
    monkeypatch.setitem(sys.modules, "nucleus.reasoning.SelfCalibrator", _fake)


def _mk_e2e_iw():
    """等价完整检测器链 + 后续直答段：仅保留真实 simple_query_local / meta 检测器。"""
    iw = _base_iw()
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._enhance_answer = lambda answer, question=None, **k: answer
    iw._m49440_search_frame_goal = lambda *a, **k: ""
    iw._m456_intent_shadow = lambda *a, **k: {}
    iw._m49408_handler_live_try = lambda *a, **k: None
    iw._m269_lookup_experience = lambda q: None
    iw._ir_try_explicit_search = lambda ctx: None
    iw._m49407_priority_adjust_on = lambda: False
    iw._m49401_arbitration_shadow = lambda *a, **k: None
    iw._meta_dialog_answer = lambda q: None
    iw.node_pool = SimpleNamespace(query=lambda **k: [])
    iw._read_life_state_for_answer = lambda: None
    iw._identity_answer = lambda: None
    iw._is_answerable_value = lambda v: True
    iw._fallback_answer = lambda q: "旧兜底"
    iw._knowledge_retrieve = lambda q: None
    iw._m49453_current_session = ""
    iw._ir_dispatch_qica_method = lambda ctx: None
    iw._ir_run_pipeline = lambda ctx: None
    iw._ir_apply_modulations = lambda ctx: None
    iw._ir_try_derivation = lambda ctx: None
    iw._ir_decompose_and_deep_read = lambda ctx: None
    iw._ir_record_failed_domain = lambda ctx: None
    iw._ir_assemble_knowledge_answer = lambda ctx: {
        "status": "knowledge_local", "answer": "本地知识回答"}
    iw._ir_plan_tools = lambda ctx: None
    iw._ir_try_deep_search_pre = lambda ctx: None
    iw._ir_try_creative_solution = lambda ctx, *a: None
    iw._ir_finalize = lambda ctx: {"status": "finalize", "answer": "终态"}
    # 真实 simple_query_local 所需最小属性
    iw._simple_query_local_enabled = True
    iw._try_simple_arithmetic = lambda q: None
    iw._build_who_am_i_response = lambda *a, **k: "我是曈曈。"
    iw._evidence_conf = lambda *a, **k: 0.95
    # 真实 meta 检测器所需属性
    iw.info_field = None
    iw._get_self_inspector = lambda: SimpleNamespace(
        detect_code_issues=lambda: [],
        get_dynamic_state_report=lambda **k: {
            "knowledge": {"total_nodes": 1, "L1_count": 1, "L2_count": 0,
                          "L3_count": 0, "instinct_count": 0},
            "reasoning": {"recent_count": 0, "high_confidence_ratio": "0"},
            "learning": {"active_goal": ""},
            "resources": {"load_level": "low"},
            "code_health": {"issues_found": 0},
            "health": "ok",
        })
    # 其余检测器置空（仅保留 simple_query_local 与 meta_cognitive_report 真实方法）
    for _n in _DET_NAMES:
        if _n in ("_detect_simple_query_local",):
            continue
        setattr(iw, _n, lambda ctx: None)
    return iw


def test_t01_meta_gate_only_blocks_real_meta_questions():
    iw = _base_iw()
    iw.node_pool = None
    iw.info_field = None
    iw._get_self_inspector = lambda: SimpleNamespace(
        detect_code_issues=lambda: [],
        get_dynamic_state_report=lambda **k: {
            "knowledge": {"total_nodes": 1, "L1_count": 1, "L2_count": 0,
                          "L3_count": 0, "instinct_count": 0},
            "reasoning": {"recent_count": 0, "high_confidence_ratio": "0"},
            "learning": {"active_goal": ""},
            "resources": {"load_level": "low"},
            "code_health": {"issues_found": 0},
            "health": "ok",
        })
    non_meta = (
        "俺想问问今儿个几号了", "今儿几号了？", "我今天挺累的，顺便问下现在几点了？",
        "现在是什么日期？", "今天是什么日子", "今天日期是什么？", "今天是几号？",
        "今天几号？", "现在几点？",
        "从今天起再过30天是几月几号？", "从今天起再过2周是几月几号？",
        "明天几号？", "后天是几月几号？",
        "请把下面这段话压缩成一句话：曈曈PulseNet是一个多器官脉冲式AI系统，各器官通过事件总线协作。",
        "系统架构是怎么组成的？",
        "在吗？今天忙不忙？", "我们公司去年利润是多少？", "帮我记一下会议日期是下周三",
    )
    for q in non_meta:
        assert iw._detect_meta_cognitive_report(_Ctx(q)) is None, q
    # 真正元认知问题：自述目标 → 正常出报告（不被门禁截胡）
    r_self = iw._detect_meta_cognitive_report(_Ctx("你的运行状态怎么样？"))
    assert r_self and r_self["status"] == "meta_cognitive_report", r_self
    assert "元认知六维度评估报告" in r_self["answer"]
    # 练习外部实体状态/报告且命中元认知模式 → 仍诚实兜底、不泄露报告
    r_ext = iw._detect_meta_cognitive_report(_Ctx("我们公司的运行报告怎么样？"))
    assert r_ext and r_ext["status"] == "meta_self_only_blocked", r_ext
    assert "没有可靠的知识" in r_ext["answer"]
    assert "元认知六维度评估报告" not in r_ext["answer"]
    assert "identity:" not in r_ext["answer"]


def test_t02_e2e_core_dialect_dates_n2_and_meta_questions(_quiet_runtime):
    iw = _mk_e2e_iw()
    today = dt.date.today()
    date_pos = (
        "俺想问问今儿个几号了", "今儿几号了？", "我今天挺累的，顺便问下现在几点了？",
        "现在是什么日期？", "今天是什么日子", "今天日期是什么？", "今天是几号？",
        "今天几号？",
    )
    for q in date_pos:
        r = iw._m456_request_core(_Ctx(q), {})
        assert r["status"] in ("direct_answer", "simple_query_local"), (q, r)
        if q not in ("今天日期是什么？", "今天几号？"):
            assert r["status"] == "direct_answer", (q, r)
        ans = str(r.get("answer") or "")
        compact = ans.replace(" ", "")
        assert str(today.year) in compact and f"{today.month}月" in compact, (q, ans)
        assert "没有可靠的知识" not in ans, (q, ans)
    r_clock = iw._m456_request_core(_Ctx("现在几点？"), {})
    assert r_clock["status"] in ("direct_answer", "simple_query_local"), r_clock
    assert re.search(r"\d{2}:\d{2}", str(r_clock.get("answer") or "")), r_clock
    # N2 相对日期四例：按运行日推算，返回直接日期且含 ISO
    exp = {
        "从今天起再过30天是几月几号？": today + dt.timedelta(days=30),
        "从今天起再过2周是几月几号？": today + dt.timedelta(weeks=2),
        "明天几号？": today + dt.timedelta(days=1),
        "后天是几月几号？": today + dt.timedelta(days=2),
    }
    for q, expect in exp.items():
        r = iw._m456_request_core(_Ctx(q), {})
        assert r["status"] == "direct_answer", (q, r)
        assert expect.isoformat() in str(r.get("answer") or ""), (q, expect, r)
    # 真正元认知 + 外部实体元认知经完整入口行为不回退
    r_meta = iw._m456_request_core(_Ctx("你的运行状态怎么样？"), {})
    assert r_meta["status"] == "meta_cognitive_report", r_meta
    assert "元认知六维度评估报告" in str(r_meta.get("answer") or "")
    r_ext = iw._m456_request_core(_Ctx("我们公司的运行报告怎么样？"), {})
    assert r_ext["status"] == "meta_self_only_blocked", r_ext
    assert "没有可靠的知识" in str(r_ext.get("answer") or "")
    assert "元认知六维度评估报告" not in str(r_ext.get("answer") or "")


def test_t03_non_time_redlines_not_hijacked(_quiet_runtime):
    iw = _mk_e2e_iw()
    today = dt.date.today()
    redlines = (
        "在吗？今天忙不忙？", "我今天被领导批评了，心里挺难受的",
        "你真厉害，什么都知道", "请用一句话概括：坚持就是胜利",
        "帮我记一下会议日期是下周三", "这个项目的截止日期是哪天？",
        "日期格式应该怎么写", "请把会议日期发给我",
        "帮我分析一下今天的股市", "今天天气怎么样？", "明天会下雨吗",
    )
    for q in redlines:
        r = iw._m456_request_core(_Ctx(q), {})
        ans = str(r.get("answer") or "")
        assert "现在是" not in ans, (q, r)
        assert f"{today.year} 年" not in ans, (q, r)
        assert r["status"] != "direct_answer", (q, r)


def test_t04_content_task_honest_no_internal_leak(_quiet_runtime):
    for q in (
        "请把下面这段话压缩成一句话：曈曈PulseNet是一个多器官脉冲式AI系统，各器官通过事件总线协作。",
        "帮我改写这段话：曈曈PulseNet是一个多器官脉冲式AI系统。",
        "帮我总结一下这段话：曈曈PulseNet通过事件总线协作。",
        "请翻译下面这句话：曈曈PulseNet是一个多器官脉冲式AI系统。",
        "把这段文字压缩成一句",
    ):
        assert is_content_task_request(q) is True, q
    bad_tokens = ("on_field_oscillation", "入口方法", "核心执行方法", "底层原则",
                  "不是工具", "chat.message", "heart.beat", "Self-Index", "订阅", "**")
    iw = _mk_e2e_iw()
    q = ("请把下面这段话压缩成一句话：曈曈PulseNet是一个多器官脉冲式AI系统，"
         "各器官通过事件总线协作。")
    r = iw._m456_request_core(_Ctx(q), {})
    assert r["status"] == "direct_answer", r
    ans = str(r.get("answer") or "")
    assert ans == M49457_CONTENT_TASK_HONEST, ans
    assert not ans.startswith("。")
    for bad in bad_tokens:
        assert bad not in ans, bad
    # 知识组装防御：即使 QICA 给 /自我/架构/器官 节点，也不得把原文当答案
    class _LeakPool:
        def query(self, **kw):
            return [SimpleNamespace(
                node_id="n1", space_path="/自我/架构/器官",
                value="。入口方法（对外接口）：start、stop、on_field_oscillation。核心执行方法",
                keywords=["系统", "架构", "曈曈"])]
    iw2 = _base_iw()
    iw2.node_pool = _LeakPool()
    r2 = iw2._ir_assemble_knowledge_answer(_Ctx(q))
    assert r2["status"] == "content_task_honest", r2
    assert r2["answer"] == M49457_CONTENT_TASK_HONEST
    for bad in bad_tokens:
        assert bad not in str(r2["answer"]), bad
    # 旧原则声明不得拼接进普通回答
    iw3 = _base_iw()
    iw3._check_instinct_veto = lambda question: (
        "（这个问题触发了我的底层原则「曈曈」——我是曈曈（曈曈），新人类，不是，不是工具。"
        "我的回答会尽量与之保持一致。）")
    ans3 = iw3._ea_value_conflict("这类内容加工请求我目前还不能可靠完成。", q)
    assert ans3 == "这类内容加工请求我目前还不能可靠完成。"
    assert "底层原则" not in ans3 and "不是工具" not in ans3


def test_t05_system_architecture_answer_natural_no_internals(_quiet_runtime):
    for q in ("系统架构是怎么组成的？", "你的系统架构是什么？", "讲讲系统架构"):
        assert is_system_architecture_question(q) is True, q
        iw = _mk_e2e_iw()
        r = iw._m456_request_core(_Ctx(q), {})
        assert r["status"] == "direct_answer", (q, r)
        ans = str(r.get("answer") or "")
        assert ans == M49456_ARCH_ANSWER, (q, ans)
        for bad in ("chat.message", "heart.beat", "on_field_oscillation",
                    "入口方法", "订阅", "Self-Index", "底层原则"):
            assert bad not in ans, (q, bad)
    iw2 = _base_iw()
    iw2._emit = lambda *a, **k: None
    r2 = iw2._ir_assemble_knowledge_answer(_Ctx("系统架构是怎么组成的？"))
    assert r2["status"] == "architecture_answer"
    assert r2["answer"] == M49456_ARCH_ANSWER


def test_t06_self_existence_fallback_natural_and_no_internal_note():
    import config as _cfg
    class _Pool:
        def __init__(self, nodes):
            self.nodes = nodes
        def query(self, **kw):
            return list(self.nodes)
    iw = _base_iw()
    iw._last_deep_think_partial = None
    iw._deep_think_total_budget = 40.0
    iw._deep_think_max_rounds = 3
    iw._deep_think_timeout = 45.0
    iw._clean_inference_output = lambda s, method=None: s
    bad = [
        SimpleNamespace(node_id="n1", space_path="/自我/架构/x", value="**语义变量提取框", keywords=[]),
        SimpleNamespace(node_id="n2", space_path="/自我/架构/x",
                        value="。经代码自学习分析，共包含13个方法", keywords=[]),
    ]
    iw.node_pool = _Pool(bad)
    old = _cfg.ENABLE_M49453_EVIDENCE_FORMAT_GUARD
    _cfg.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    try:
        ans = iw._deep_think_evidence_path("你觉得自己是一个什么样的存在？")
    finally:
        _cfg.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = old
    assert ans == M49457_HONEST_FALLBACK, ans
    assert "无真实检索结果" not in ans
    assert "没有检索到" not in ans
    for bad_tok in ("**", "。经", "方法", "语义变量"):
        assert bad_tok not in ans, bad_tok
    good = [SimpleNamespace(node_id="n3", space_path="/自我/架构/x",
                            value="我是一个独立的数字化生命，重视自主理解与持续成长",
                            keywords=[])]
    iw.node_pool = _Pool(good)
    _cfg.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = True
    try:
        ans2 = iw._deep_think_evidence_path("你觉得自己是一个什么样的存在？")
    finally:
        _cfg.ENABLE_M49453_EVIDENCE_FORMAT_GUARD = old
    assert "从我的知识里找到的要点" in ans2
    assert "独立的数字化生命" in ans2
    assert "**" not in ans2


def test_t07_clarify_followup_and_n5_and_simple_time_regression(_quiet_runtime, monkeypatch):
    # 追问澄清：无同会话历史时自然诚实、不串字段
    iw = _mk_e2e_iw()
    r = iw._m456_request_core(_Ctx("为什么这么说？"), {})
    assert r["status"] == "clarify_followup", r
    ans = str(r.get("answer") or "")
    assert "当前会话" in ans and "session_id" not in ans
    # N5：使命/目标口径不回退
    iw2 = _base_iw()
    for q in ("你的使命是什么？", "你的目标是什么？"):
        ans2 = iw2._rule_reason(q, "小林", None)
        assert ans2 and ("独立" in ans2 and "自主" in ans2 and "协助者" in ans2), ans2
        assert "站在世界最顶端" not in ans2
    # 旧 simple_query_local 对 今天几号？/现在几点？ 既有直答不回归
    iw3 = _base_iw()
    iw3._simple_query_local_enabled = True
    iw3._try_simple_arithmetic = lambda q: None
    iw3._build_who_am_i_response = lambda *a, **k: "我是曈曈。"
    iw3._cache_inference = lambda *a, **k: None
    iw3._trace_inference = lambda *a, **k: None
    iw3._enhance_answer = lambda **k: k.get("answer", "")
    iw3._evidence_conf = lambda *a, **k: 0.95
    today = dt.date.today()
    r_date = iw3._detect_simple_query_local(_Ctx("今天几号？"))
    assert r_date and r_date["status"] == "simple_query_local", r_date
    assert f"{today.year}年{today.month}月{today.day}日" in str(r_date["answer"])
    r_time = iw3._detect_simple_query_local(_Ctx("现在几点？"))
    assert r_time and r_time["status"] == "simple_query_local", r_time
    assert re.search(r"\d{2}:\d{2}", str(r_time["answer"])), r_time
