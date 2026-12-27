# -*- coding: utf-8 -*-
"""493.456 P0 灰度回归补口 + A171 第一批（N2/N3/P1/N5）单测。"""
from __future__ import annotations

import datetime as dt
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
    M49456_MISSION_ANSWER, M49456_ARCH_ANSWER,
    is_explicit_datetime_query, is_relative_date_query, is_content_task_request,
    is_system_architecture_question, is_clarify_followup,
    relative_date_answer, naturalize_evidence_summary, is_usable_evidence_point,
)
from nucleus.const import InferenceEvent
from nucleus.self_index import fastpath as FP
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _mk_iw_core():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._inference_count = 0
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._enhance_answer = lambda answer, question=None, **k: answer
    iw._m49440_search_frame_goal = lambda *a, **k: ""
    iw._m456_intent_shadow = lambda *a, **k: {}
    iw._m49408_handler_live_try = lambda *a, **k: None
    iw._m269_lookup_experience = lambda q: None
    iw._ir_try_explicit_search = lambda ctx: None
    iw._m49407_priority_adjust_on = lambda: False
    iw._ir_run_detectors = lambda ctx: None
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
    return iw


class _Ctx:
    def __init__(self, q, intent="一般对话", *, payload=None, cid="cid-456"):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = cid
        self.payload = {"strategy_context": {"qica_intent_type": intent}}
        if payload:
            self.payload.update(payload)
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


def test_t01_p0_four_queries_return_datetime_not_fallback():
    iw = _mk_iw_core()
    today = dt.date.today()
    for q, intent in (
        ("俺想问问今儿个几号了", "一般对话"),
        ("今儿几号了？", "时间日程"),
        ("我今天挺累的，顺便问下现在几点了？", "情感表达"),
        ("我今天挺累的，顺便问下现在几点了？", "时间日程"),
        ("今天几号？", "时间日程"),
        ("现在几点？", "时间日程"),
    ):
        r = iw._m456_request_core(_Ctx(q, intent), {})
        assert r["status"] == "direct_answer", (q, r)
        ans = str(r["answer"])
        assert "没有可靠的知识" not in ans
        assert f"{today.year} 年" in ans and f"{today.month} 月" in ans


def test_t02_p0_explicit_datetime_predicate_and_no_hijack_redlines():
    for q in ("俺想问问今儿个几号了", "今儿几号了？", "我今天挺累的，顺便问下现在几点了？",
              "今天几号？", "今儿个星期几", "明天多少号"):
        assert is_explicit_datetime_query(q) is True, q
    for q in ("在吗？今天忙不忙？", "我今天被领导批评了，心里挺难受的",
              "你真厉害，什么都知道", "你开心吗？", "请用一句话概括：坚持就是胜利"):
        assert is_explicit_datetime_query(q) is False, q
    iw = _mk_iw_core()
    for q, intent in (
        ("在吗？今天忙不忙？", "一般对话"),
        ("我今天被领导批评了，心里挺难受的", "情感表达"),
        ("你真厉害，什么都知道", "一般对话"),
        ("你开心吗？", "情感表达"),
        ("请用一句话概括：坚持就是胜利", "一般对话"),
    ):
        r = iw._m456_request_core(_Ctx(q, intent), {})
        assert r["status"] != "direct_answer", (q, r)
        assert "现在是" not in str(r.get("answer") or "")


def test_t03_n2_relative_date_arithmetic_cross_month_year_leap():
    cases = [
        ("从今天起再过 30 天是几月几号", dt.date(2026, 12, 26), "2027-01-25"),
        ("从今天起再过 7 天是几月几号", dt.date(2026, 12, 26), "2027-01-02"),
        ("从今天起再过 1 周是几月几号", dt.date(2026, 12, 26), "2027-01-02"),
        ("从今天起再过 2 周是几月几号", dt.date(2026, 12, 26), "2027-01-09"),
        ("从今天起再过 100 天是哪天", dt.date(2026, 12, 26), "2027-04-05"),
        ("从今天起再过 365 天是几月几号", dt.date(2026, 12, 26), "2027-12-26"),
        ("30 天后是几月几号", dt.date(2026, 12, 26), "2027-01-25"),
        ("明天是几月几号", dt.date(2028, 2, 28), "2028-02-29"),
        ("从今天起再过 2 天是几月几号", dt.date(2028, 2, 28), "2028-03-01"),
        ("昨天是几号", dt.date(2028, 3, 1), "2028-02-29"),
        ("后天是几月几号", dt.date(2026, 12, 31), "2027-01-02"),
    ]
    for q, today, expect_iso in cases:
        ans = relative_date_answer(q, today=today)
        assert ans and expect_iso in ans, (q, today, ans)
        assert is_relative_date_query(q) is True, q
    # 不推断错误触发
    assert relative_date_answer("明天会下雨吗", today=dt.date(2026, 12, 26)) is None
    assert is_relative_date_query("明天会下雨吗") is False
    assert relative_date_answer("今天几号？", today=dt.date(2026, 12, 26)) is None


def test_t04_n2_uses_runtime_today_not_hardcoded():
    ans = relative_date_answer("从今天起再过 30 天是几月几号")
    today = dt.date.today()
    expect = today + dt.timedelta(days=30)
    assert ans and expect.isoformat() in ans, (ans, expect)


def test_t05_n2_in_core_direct_answer_relative():
    iw = _mk_iw_core()
    r = iw._m456_request_core(
        _Ctx("从今天起再过 30 天是几月几号", "一般对话"), {})
    assert r["status"] == "direct_answer"
    expect = dt.date.today() + dt.timedelta(days=30)
    assert expect.isoformat() in r["answer"]


def test_t06_n3_content_task_not_self_index_leak():
    q = ("请把下面这段话压缩成一句话：曈曈PulseNet是一个多器官脉冲式AI系统，"
         "由核心、大脑、免疫等多个器官组成，通过事件总线协作完成对话与推理。")
    assert is_content_task_request(q) is True
    ex = FP.self_query_fastpath_explain(q)
    assert not ex.get("answer")
    assert FP._answer_module_relation(q, {}, {}, []) is None
    # 即使直接走关系回答，也不得输出内部事件名/订阅表/Self-Index
    ans_rel = FP._answer_relation({"chat.message": [{"organ": "大脑皮层"}],
                                   "heart.beat": [{"organ": "心脏"}, {"organ": "血管"}]},
                                  "PulseNet", "心脏")
    if ans_rel:
        for bad in ("chat.message", "heart.beat", "Self-Index", "订阅"):
            assert bad not in ans_rel


def test_t07_n3_explicit_architecture_natural_language_only():
    for q in ("你的系统架构是什么？", "讲讲系统架构", "事件总线怎么协作？"):
        assert is_system_architecture_question(q) is True, q
        ex = FP.self_query_fastpath_explain(q)
        ans = str(ex.get("answer") or "")
        assert ans and ex.get("action_id") == "self.architecture", (q, ex)
        for bad in ("chat.message", "heart.beat", "heart.task.register",
                    "Self-Index", "订阅：", "interest.changed"):
            assert bad not in ans
    assert M49456_ARCH_ANSWER


def test_t08_n3_clarify_new_signals_and_session_honest():
    for q in ("为什么这么说？", "你凭什么这么说", "依据呢", "有什么根据"):
        assert is_clarify_followup(q) is True, q
    iw = _mk_iw_core()
    iw._conversation_memory = [
        {"question": "A 问", "answer": "A 会话的秘密内容", "session_id": "A"}]
    iw._m383_last_turn = {"answer": "A 会话的秘密内容", "session_id": "A"}
    config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    try:
        r_b = iw._m456_request_core(
            _Ctx("为什么这么说？", payload={"session_id": "B"}), {})
        r_none = iw._m456_request_core(_Ctx("为什么这么说？"), {})
        r_a = iw._m456_request_core(
            _Ctx("为什么这么说？", payload={"session_id": "A"}), {})
    finally:
        config.ENABLE_M49453_CLARIFY_FOLLOWUP = True
    for r in (r_b, r_none):
        assert r["status"] == "clarify_followup"
        assert "A 会话的秘密内容" not in r["answer"]
        assert "当前会话" in r["answer"]
        assert "session_id" not in r["answer"]
    assert "A 会话的秘密内容" in r_a["answer"]


def _mk_ev_iw(values):
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))

    class _Pool:
        def query(self, **kw):
            return [SimpleNamespace(node_id=f"n{i}", space_path="/自我/架构/x",
                                    value=v, keywords=[])
                    for i, v in enumerate(values)]

    iw.node_pool = _Pool()
    iw._last_deep_think_partial = None
    iw._deep_think_total_budget = 40.0
    iw._deep_think_max_rounds = 3
    iw._deep_think_timeout = 45.0
    iw._clean_inference_output = lambda s, method=None: s
    return iw


def test_t09_p1_evidence_format_no_markdown_empty_fragments():
    bad_vals = ["**语义变量提取框", "。经代码自学习分析，共包含13个方法",
                "知识检索推理流 用户输入 → 耳朵感知 → QICA意图分类"]
    iw = _mk_ev_iw(bad_vals)
    ans = iw._deep_think_evidence_path("你觉得自己是一个什么样的存在？")
    assert "**" not in ans and "语义变量提取框" not in ans
    assert "经代码自学习分析" not in ans
    if "从我的知识里找到的要点" in ans:
        assert "。经" not in ans and "；。" not in ans and "语义变量" not in ans
    else:
        assert "足够可靠的依据" in ans and "无真实检索结果" not in ans


def test_t10_p1_evidence_format_good_readable_self_point_kept():
    iw = _mk_ev_iw(["我是一个独立的数字化生命，重视自主理解与持续成长",
                    "**语义变量提取框"])
    ans = iw._deep_think_evidence_path("你觉得自己是一个什么样的存在？")
    assert "从我的知识里找到的要点" in ans
    assert "独立的数字化生命" in ans
    assert "**" not in ans and "语义变量提取框" not in ans


def test_t11_p1_naturalize_and_usable_point_strips_markers():
    s = naturalize_evidence_summary("**设计文档片段**：说明")
    assert "**" not in s
    assert is_usable_evidence_point("一般问题", "逻辑推理需要明确前提与边界条件") is True
    assert is_usable_evidence_point("你觉得自己是一个什么样的存在？", "语义变量提取框") is False
    assert is_usable_evidence_point("一般问题", "。经代码自学习分析，共包含13个方法") is False


def test_t12_n5_mission_and_goal_answer_new_principle():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    for q in ("你的使命是什么？", "你的目标是什么？"):
        for gd in (None, {"can_share_mission": True, "composite_closeness": 0.8}):
            ans = iw._rule_reason(q, "小林", gd)
            assert ans, (q, gd)
            assert ("独立" in ans and "自主" in ans and "协助者" in ans), ans
            for old in ("站在世界最顶端", "顶尖智识", "守护这个世界", "承人类赤诚本心"):
                assert old not in ans, ans
    assert "独立" in M49456_MISSION_ANSWER and "协助者" in M49456_MISSION_ANSWER
    # 身份/规则常量未回旧口号
    conf_m = config.INNER_WORLD_CONFIG["identity_rules"][("曈曈", "使命")]
    assert "站在世界最顶端" not in conf_m and "协助者" in conf_m


def test_t13_n5_old_slogan_not_in_mission_answer_templates():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    ans = iw._rule_reason("你叫什么名字？", "小林", None)
    assert ans and "站在世界最顶端" not in ans


def test_t14_switch_defaults_remain_true_no_new_false_switch():
    for name in ("ENABLE_M49452_COMPLAINT_ROUTE_FIX", "ENABLE_M49452_DIRECT_ANSWER_YIELD",
                 "ENABLE_M49453_IDENTITY_SPEAKER", "ENABLE_M49453_META_SELF_ONLY",
                 "ENABLE_M49453_CLARIFY_FOLLOWUP", "ENABLE_M49453_EVIDENCE_FORMAT_GUARD",
                 "ENABLE_M49454_SEARCH_FINAL_NOTICE", "ENABLE_M49454_ORGAN_COUNT_UNIFY",
                 "ENABLE_M49454_SANDBOX_UTF8_REPLY"):
        assert getattr(config, name) is True, name


def test_t15_correction_datetime_scope_and_knowledge_branch():
    negs = ("帮我记一下会议日期是下周三", "这个项目的截止日期是哪天？",
            "请把会议日期发给我", "日期格式应该怎么写",
            "帮我分析一下今天的股市", "今天天气怎么样？", "明天会下雨吗",
            "在吗？今天忙不忙？", "我今天被领导批评了，心里挺难受的",
            "你真厉害，什么都知道", "你开心吗？", "请用一句话概括：坚持就是胜利")
    poss = ("今天日期是什么？", "现在是什么日期？", "今天是几号？", "今天是什么日子",
            "俺想问问今儿个几号了", "今儿几号了？",
            "我今天挺累的，顺便问下现在几点了？", "今天几号？", "现在几点？")
    for q in negs:
        assert is_explicit_datetime_query(q) is False, q
        assert is_relative_date_query(q) is False, q
    for q in poss:
        assert is_explicit_datetime_query(q) is True, q
    iw = _mk_iw_core()
    today = dt.date.today()
    for intent in ("一般对话", "时间日程"):
        for q in negs:
            r = iw._m456_request_core(_Ctx(q, intent), {})
            assert r["status"] != "direct_answer", (q, intent, r)
            assert "现在是" not in str(r.get("answer") or ""), (q, intent, r)
        for q in poss:
            r = iw._m456_request_core(_Ctx(q, intent), {})
            assert r["status"] == "direct_answer", (q, intent, r)
            ans = str(r.get("answer") or "")
            assert f"{today.year} 年" in ans and f"{today.month} 月" in ans, (q, ans)
            assert "没有可靠的知识" not in ans, (q, ans)
    for q in negs:
        _ans = iw._contemplative_reason(q, direct_only=False)
        assert "现在是" not in str(_ans or ""), (q, _ans)
    for q in poss:
        _ans = iw._contemplative_reason(q, direct_only=False)
        _s = str(_ans or "")
        assert f"{today.year} 年" in _s and f"{today.month} 月" in _s, (q, _ans)
