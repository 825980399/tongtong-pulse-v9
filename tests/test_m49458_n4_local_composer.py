# -*- coding: utf-8 -*-
"""493.458 N4：纯本地通用对话/文本任务最小闭环 + 会话内第一句话回溯。"""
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
from nucleus.a170_guards import M49456_ARCH_ANSWER, M49457_CONTENT_TASK_HONEST
from nucleus.local_response_composer import compose
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Ctx:
    def __init__(self, q, intent="一般对话", *, payload=None):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = "cid-n4"
        self.payload = {"strategy_context": {"qica_intent_type": intent}}
        if payload:
            self.payload.update(payload)
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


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


def _mk_core_iw():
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
    iw._m49401_arbitration_shadow = lambda *a, **k: None
    iw._meta_dialog_answer = lambda q: None
    iw.node_pool = SimpleNamespace(query=lambda **k: [])
    iw.info_field = None
    iw._read_life_state_for_answer = lambda: None
    iw._identity_answer = lambda: None
    iw._is_answerable_value = lambda v: True
    iw._fallback_answer = lambda q: "旧兜底"
    iw._knowledge_retrieve = lambda q: None
    iw._identity_lookup = lambda q: ""
    iw._m49453_current_session = ""
    iw._conversation_memory = []
    iw._m383_last_turn = None
    iw._ir_dispatch_qica_method = lambda ctx: None
    iw._ir_run_pipeline = lambda ctx: None
    iw._ir_apply_modulations = lambda ctx: None
    iw._ir_try_derivation = lambda ctx: None
    iw._ir_decompose_and_deep_read = lambda ctx: None
    iw._ir_record_failed_domain = lambda ctx: None
    iw._ir_plan_tools = lambda ctx: None
    iw._ir_try_deep_search_pre = lambda ctx: None
    iw._ir_try_creative_solution = lambda ctx, *a: None
    iw._ir_finalize = lambda ctx: {"status": "finalize", "answer": "终态"}
    for _n in ("_detect_simple_query_local", "_detect_complaint_correction",
               "_detect_pure_emotion", "_detect_force_deep_think",
               "_detect_multi_step_task", "_detect_multi_branch_think",
               "_detect_branch_expand_request", "_detect_health_check",
               "_detect_deep_review_report", "_detect_meta_cognitive_report",
               "_detect_long_term_evolution", "_detect_rule_reason",
               "_detect_experience_route", "_detect_conflict_exclusive",
               "_detect_file_analysis", "_detect_code_call_chain",
               "_detect_simple_logic", "_detect_composite_logic",
               "_detect_symbolic_reason", "_detect_cognitive_operator"):
        setattr(iw, _n, lambda ctx: None)
    return iw


_FALLBACK_BAD = ("没有可靠的知识", "没有足够可靠的依据", "无真实检索结果", "**",
                 "identity:", "organ_count", "元认知")


def test_t01_composer_all_samples_direct():
    cases = {
        "你真厉害，什么都知道": "compliment",
        "我今天被领导批评了，心里挺难受的": "comfort",
        "你能安慰我一下吗？": "comfort",
        "你觉得自己有什么局限？": "limitations",
        "你有什么不会的？": "limitations",
        "请用一句话概括：坚持就是胜利": "summarize_one_sentence",
        "把这句话改得更客气一点：你马上来一下": "polite_rewrite",
        "帮我写个通知：明天上午9点在三楼会议室开会": "write_notice",
        "把 3、1、2 从小到大排序": "sort_numbers",
    }
    for q, cap in cases.items():
        r = compose(q, {})
        assert r["handled"] is True and r["capability"] == cap, (q, r)
        ans = str(r["answer"])
        assert ans and not re.match(r"^[，。；\s]", ans), (q, ans)
        for bad in _FALLBACK_BAD:
            assert bad not in ans, (q, bad, ans)
    # 具体验收点
    r = compose("你真厉害，什么都知道", {})
    assert "谢谢" in r["answer"] and "什么都知道" not in r["answer"]
    r = compose("我今天被领导批评了，心里挺难受的", {})
    assert ("难受" in r["answer"] or "陪" in r["answer"]) and "现在是" not in r["answer"]
    assert "2026" not in r["answer"]
    r = compose("你能安慰我一下吗？", {})
    assert ("听" in r["answer"] or "陪" in r["answer"]) and "现在是" not in r["answer"]
    r = compose("你觉得自己有什么局限？", {})
    assert "边界" in r["answer"] and "通用文本" in r["answer"]
    r = compose("请用一句话概括：坚持就是胜利", {})
    assert "坚持" in r["answer"] and "胜利" in r["answer"]
    assert "请用一句话概括" not in r["answer"] and len(r["answer"]) <= 40
    r = compose("把这句话改得更客气一点：你马上来一下", {})
    assert any(k in r["answer"] for k in ("请", "麻烦")) and "谢谢" in r["answer"]
    assert "马上来" in r["answer"]
    r = compose("帮我写个通知：明天上午9点在三楼会议室开会", {})
    ans = r["answer"]
    assert "通知" in ans and "明天上午9点" in ans and "三楼会议室" in ans and "开会" in ans, ans
    r = compose("把 3、1、2 从小到大排序", {})
    assert r["answer"] == "1、2、3", r["answer"]


def test_t02_composer_recall_context_isolation_and_empty_overrange():
    r_a = compose("我最开始问你的第一句话是什么？", {"recent_user_messages": ["你好"]})
    assert r_a["handled"] and r_a["capability"] == "session_recall"
    assert "你好" in r_a["answer"]
    r_none = compose("我最开始问你的第一句话是什么？", {"recent_user_messages": []})
    assert r_none["handled"] and "当前会话" in r_none["answer"]
    assert "你好" not in r_none["answer"]
    for bad in _FALLBACK_BAD:
        assert bad not in r_none["answer"], bad
    # 空输入/超范围：composer 不处理（交回既有兜底）
    for q in ("", "   ", "帮我写一篇800字作文", "写一段代码实现快速排序"):
        r = compose(q, {})
        assert r["handled"] is False, (q, r)


def test_t03_e2e_core_n4_all_samples_and_session_isolation(_quiet_runtime):
    iw = _mk_core_iw()
    samples = {
        "你真厉害，什么都知道": "local_composer_compliment",
        "我今天被领导批评了，心里挺难受的": "local_composer_comfort",
        "你能安慰我一下吗？": "local_composer_comfort",
        "你觉得自己有什么局限？": "local_composer_limitations",
        "你有什么不会的？": "local_composer_limitations",
        "请用一句话概括：坚持就是胜利": "local_composer_summarize_one_sentence",
        "把这句话改得更客气一点：你马上来一下": "local_composer_polite_rewrite",
        "帮我写个通知：明天上午9点在三楼会议室开会": "local_composer_write_notice",
        "把 3、1、2 从小到大排序": "local_composer_sort_numbers",
    }
    for q, status in samples.items():
        r = iw._m456_request_core(_Ctx(q), {})
        assert r["status"] == status, (q, r)
        ans = str(r.get("answer") or "")
        assert ans
        for bad in _FALLBACK_BAD:
            assert bad not in ans, (q, bad, ans)
    # 会话内第一句话回溯 + 跨会话隔离
    r1 = iw._m456_request_core(_Ctx("你好", payload={"session_id": "S-A"}), {})
    assert isinstance(r1, dict) and r1.get("status")
    r2 = iw._m456_request_core(_Ctx("在吗", payload={"session_id": "S-B"}), {})
    assert isinstance(r2, dict) and r2.get("status")
    ra = iw._m456_request_core(_Ctx("我最开始问你的第一句话是什么？",
                                    payload={"session_id": "S-A"}), {})
    assert ra["status"] == "local_composer_session_recall", ra
    assert "你好" in str(ra["answer"]) and "在吗" not in str(ra["answer"])
    rb = iw._m456_request_core(_Ctx("我最开始问你的第一句话是什么？",
                                    payload={"session_id": "S-B"}), {})
    assert rb["status"] == "local_composer_session_recall", rb
    assert "在吗" in str(rb["answer"]) and "你好" not in str(rb["answer"])
    r_new = iw._m456_request_core(_Ctx("我最开始问你的第一句话是什么？",
                                       payload={"session_id": "S-NEW"}), {})
    assert r_new["status"] == "local_composer_session_recall", r_new
    assert "当前会话" in str(r_new["answer"])
    assert "你好" not in str(r_new["answer"]) and "在吗" not in str(r_new["answer"])


def test_t04_core_existing_paths_not_stolen_by_n4_or_facts(_quiet_runtime):
    iw = _mk_core_iw()
    today = dt.date.today()
    r_date = iw._m456_request_core(_Ctx("今天日期是什么？"), {})
    assert r_date["status"] == "direct_answer", r_date
    ans = str(r_date["answer"]).replace(" ", "")
    assert str(today.year) in ans and f"{today.month}月" in ans, ans
    r_n2 = iw._m456_request_core(_Ctx("明天几号？"), {})
    exp = today + dt.timedelta(days=1)
    assert r_n2["status"] == "direct_answer" and exp.isoformat() in str(r_n2["answer"])
    r_arch = iw._m456_request_core(_Ctx("系统架构是怎么组成的？"), {})
    assert r_arch["status"] == "direct_answer"
    assert r_arch["answer"] == M49456_ARCH_ANSWER
    r_comp = iw._m456_request_core(
        _Ctx("请把下面这段话压缩成一句话：畈畈PulseNet是一个多器官脉冲式AI系统，各器官通过事件总线协作。"), {})
    assert r_comp["answer"] == M49457_CONTENT_TASK_HONEST, r_comp
    for q in ("帮我记一下会议日期是下周三", "这个项目的截止日期是哪天？",
              "在吗？今天忙不忙？", "今天天气怎么样？"):
        r = iw._m456_request_core(_Ctx(q), {})
        assert "现在是" not in str(r.get("answer") or ""), (q, r)
        assert str(today.year) not in str(r.get("answer") or ""), (q, r)
