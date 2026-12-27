# -*- coding: utf-8 -*-
"""493.458补正：N4 排序/QICA knowledge_retrieve 路由不截胡 + 皮层直答轮首句入会话记录。"""
from __future__ import annotations

import datetime as dt
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.a170_guards import M49456_ARCH_ANSWER, M49457_CONTENT_TASK_HONEST
from nucleus.session_user_history import (
    get_user_messages, record_user_message, reset_session_user_history,
)
from organs.brain.PulseCortex import PulseCortex
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Ctx:
    def __init__(self, q, intent="一般对话", *, payload=None, cid="cid-corr"):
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


def _mk_iw():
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
    iw.node_pool = None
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


class _ExplodePool:
    def query(self, *a, **k):
        raise AssertionError("QICA 知识模板/node_pool 不应在 composer 命中前被调用")


def _core_iw():
    iw = _mk_iw()
    iw.node_pool = SimpleNamespace(query=lambda **k: [])
    return iw


def test_t01_qica_knowledge_retrieve_route_n4_samples_not_hijacked():
    iw = _mk_iw()
    iw.node_pool = _ExplodePool()
    cases = {
        "把 3、1、2 从小到大排序": ("local_composer_sort_numbers", "1、2、3"),
        "你真厉害，什么都知道": ("local_composer_compliment", "谢谢你的认可"),
        "我今天被领导批评了，心里挺难受的": ("local_composer_comfort", "难受"),
        "你能安慰我一下吗？": ("local_composer_comfort", "当然可以"),
        "你觉得自己有什么局限？": ("local_composer_limitations", "边界"),
        "你有什么不会的？": ("local_composer_limitations", "边界"),
        "请用一句话概括：坚持就是胜利": ("local_composer_summarize_one_sentence", "坚持就能取得胜利"),
        "把这句话改得更客气一点：你马上来一下": ("local_composer_polite_rewrite", "可以吗"),
        "帮我写个通知：明天上午9点在三楼会议室开会": ("local_composer_write_notice", "三楼会议室"),
    }
    for q, (status, expected) in cases.items():
        ctx = _Ctx(q, payload={"strategy_context": {
            "qica_intent_type": "任务执行",
            "qica_suggested_method": "knowledge_retrieve",
            "qica_knowledge_paths": ["/知识"],
        }})
        r = iw._ir_qica_knowledge_retrieve(ctx, ["/知识"])
        assert r and r.get("status") == status, (q, r)
        ans = str(r.get("answer") or "")
        assert expected in ans, (q, expected, ans)
        if status == "local_composer_sort_numbers":
            assert ans == "1、2、3", ans
        assert "设计文档" not in ans and "更深入的结论我还没有" not in ans
        assert any(pl.get("method") == status for _et, pl, _k in iw.emits), (q, iw.emits[-1:])


def test_t02_core_request_hook_sort_before_qica_and_no_steal_existing_paths(_quiet_runtime):
    iw = _core_iw()
    def _no_qica(ctx):
        raise AssertionError("N4 composer 应在 _ir_dispatch_qica_method 之前命中")
    iw._ir_dispatch_qica_method = _no_qica
    ctx = _Ctx("把 3、1、2 从小到大排序", payload={"strategy_context": {
        "qica_intent_type": "任务执行",
        "qica_suggested_method": "knowledge_retrieve",
        "qica_knowledge_paths": ["/知识"],
    }})
    r = iw._m456_request_core(ctx, {})
    assert r["status"] == "local_composer_sort_numbers", r
    assert r["answer"] == "1、2、3", r
    # 内容任务/日期/N2/架构原路径不被抢
    iw2 = _core_iw()
    r_comp = iw2._m456_request_core(
        _Ctx("请把下面这段话压缩成一句话：敕敕PulseNet是一个多器官脉冲式AI系统，各器官通过事件总线协作。"), {})
    assert r_comp.get("answer") == M49457_CONTENT_TASK_HONEST, r_comp
    today = dt.date.today()
    r_date = iw2._m456_request_core(_Ctx("今天日期是什么？"), {})
    assert r_date["status"] == "direct_answer"
    compact = str(r_date["answer"]).replace(" ", "")
    assert str(today.year) in compact and f"{today.month}月" in compact
    r_n2 = iw2._m456_request_core(_Ctx("明天几号？"), {})
    exp = today + dt.timedelta(days=1)
    assert r_n2["status"] == "direct_answer" and exp.isoformat() in str(r_n2["answer"])
    r_arch = iw2._m456_request_core(_Ctx("系统架构是怎么组成的？"), {})
    assert r_arch["status"] == "direct_answer" and r_arch["answer"] == M49456_ARCH_ANSWER
    for q in ("帮我记一下会议日期是下周三", "这个项目的截止日期是哪天？", "请写一篇800字作文"):
        rr = iw2._m456_request_core(_Ctx(q), {})
        assert "现在是" not in str(rr.get("answer") or ""), (q, rr)
        assert str(today.year) not in str(rr.get("answer") or ""), (q, rr)


def test_t03_cortex_fastpath_greeting_recorded_then_recall_first(_quiet_runtime, monkeypatch):
    sid_a = "CORR-493458-A"
    sid_b = "CORR-493458-B"
    reset_session_user_history(sid_a)
    reset_session_user_history(sid_b)
    # 隔离皮层快速路外部依赖（只验证记录入口位于 fastpath 之前）
    monkeypatch.setattr(config, "ENABLE_M493_SELF_QUERY_FASTPATH", True)
    monkeypatch.setattr(config, "ENABLE_M4937_SELF_QUERY_SHADOW", False)
    monkeypatch.setattr("nucleus.dialogue_process_trace.begin", lambda *a, **k: None)
    monkeypatch.setattr("nucleus.dialogue_process_trace.mark_test_cid", lambda *a, **k: None)
    monkeypatch.setattr("nucleus.self_index.fastpath.record_self_query_shadow", lambda *a, **k: None)
    monkeypatch.setattr("nucleus.self_index.fastpath.fastpath_should_skip", lambda q: False)
    monkeypatch.setattr("nucleus.self_index.fastpath.fastpath_gray_hit", lambda *a, **k: False)
    monkeypatch.setattr("nucleus.self_index.fastpath.self_query_fastpath_explain",
                        lambda q, user_name=None: {
                            "answer": "我一直在，随时可以聊～你呢？有什么想说的？",
                            "action_id": "social.greeting", "confidence": 0.95})

    c = PulseCortex.__new__(PulseCortex)
    c._m387_user_turn_open = {}
    c._pending_messages = {}
    c._pending_inner_world = {}
    c._delegate_pending = {}
    c._remediation_pending = set()
    c._m345_lock = threading.Lock()
    c._m345_dialog_ctx = {}
    c._max_pending = 20
    c._correlation_counter = 0
    c._decision_count = 0
    c.qica = object()
    c.logs = []
    c.emits = []
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload or {}, k))
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._m49313_context_organ = lambda user=None: None
    c._m458_settle_delegate = lambda *a, **k: None
    c._dialog_mark_output_done = lambda cid: c._m387_user_turn_open.pop(cid, None)
    c.inner_world = None
    r_hello = c._on_chat_message({
        "content": "你好", "user_name": "小林",
        "correlation_id": "cid-corr-hello", "session_id": sid_a,
    })
    assert r_hello.get("status") == "self_index_fastpath", r_hello
    assert get_user_messages(sid_a) == ["你好"]

    # 后续走内在世界：先夸奖，再回到第一句；必须回答“你好”，不能答第二句
    iw = _core_iw()
    r2 = iw._m456_request_core(
        _Ctx("你真厉害，什么都知道", payload={"session_id": sid_a}, cid="cid-corr-2"), {})
    assert r2["status"] == "local_composer_compliment", r2
    r3 = iw._m456_request_core(
        _Ctx("我最开始问你的第一句话是什么？", payload={"session_id": sid_a}, cid="cid-corr-3"), {})
    assert r3["status"] == "local_composer_session_recall", r3
    assert "你好" in str(r3["answer"]), r3
    assert "你真厉害" not in str(r3["answer"]), r3
    # 新 session 无历史：诚实说没有更早提问，不借用 session A
    r4 = iw._m456_request_core(
        _Ctx("我最开始问你的第一句话是什么？", payload={"session_id": sid_b}, cid="cid-corr-4"), {})
    assert r4["status"] == "local_composer_session_recall", r4
    assert "当前会话" in str(r4["answer"]) and "你好" not in str(r4["answer"]), r4
    # 经 QICA knowledge_retrieve 路径直接驱动回溯也得到“你好”
    ctx_q = _Ctx("我最开始问你的第一句话是什么？",
                 payload={"session_id": sid_a, "strategy_context": {
                     "qica_suggested_method": "knowledge_retrieve",
                     "qica_knowledge_paths": ["/知识"]}})
    iw_q = _mk_iw()
    iw_q.node_pool = _ExplodePool()
    rq = iw_q._ir_qica_knowledge_retrieve(ctx_q, ["/知识"])
    assert rq and rq["status"] == "local_composer_session_recall", rq
    assert "你好" in str(rq["answer"]) and "你真厉害" not in str(rq["answer"])
    # 清理内存会话记录
    reset_session_user_history(sid_a)
    reset_session_user_history(sid_b)
