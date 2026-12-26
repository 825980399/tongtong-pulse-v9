# -*- coding: utf-8 -*-
"""493.452 A170-P1/P2：纠错路由会话隔离 + 直答前置按意图让路（默认关）。"""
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
from organs.brain.PulseInnerWorld import PulseInnerWorld, _m49452_is_complaint


def _iw_for_complaint():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._sanitize_answer = lambda t: t
    iw._generate_branch_with_model = lambda **k: None
    iw._conversation_memory = []
    iw._m383_last_turn = None
    return iw


class _Ctx:
    def __init__(self, q, *, cid="cid-452", payload=None, user_name="小林"):
        self.question = q
        self.user_name = user_name
        self.correlation_id = cid
        self.payload = dict(payload or {})
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}


def _mk_direct_iw():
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

    def _cont(q, direct_only=False):
        if any(k in q for k in ("今天", "几号", "星期", "几点", "现在几点")):
            return "现在是 2026 年 12 月 26 日，星期六。"
        return None

    iw._contemplative_reason = _cont
    iw._ir_dispatch_qica_method = lambda ctx: None
    iw._ir_run_pipeline = lambda ctx: None
    iw._ir_apply_modulations = lambda ctx: None
    iw._ir_try_derivation = lambda ctx: None
    iw._ir_decompose_and_deep_read = lambda ctx: None
    iw._ir_record_failed_domain = lambda ctx: None
    iw._ir_assemble_knowledge_answer = lambda ctx: {
        "status": "knowledge_local", "answer": "本地知识回答"}
    return iw


def test_t01_switch_defaults_and_v2_predicate_matrix():
    assert config.ENABLE_M49452_COMPLAINT_ROUTE_FIX is False
    assert config.ENABLE_M49452_DIRECT_ANSWER_YIELD is False
    positives = (
        "你答错了，我问的是配网定额",
        "你跑题了",
        "答非所问",
        "重新回答我刚才的问题",
        "你理解错了我的问题",
        "你刚才说错了",
        "你没答到点上",
    )
    negatives = (
        "帮我看看这段代码有没有错：print('你好')",
        "😀😀今天心情不错😀",
        "谢谢，不错",
        "这样写对不对",
        "这是错的吗",
        "我没有投诉",
    )
    for q in positives:
        assert _m49452_is_complaint(q) is True, q
    for q in negatives:
        assert _m49452_is_complaint(q) is False, q


def test_t02_switch_off_old_complaint_still_triggers_now_off_and_new_on_false():
    iw = _iw_for_complaint()
    q = "帮我看看这段代码有没有错：print('你好')"
    # 旧判据含裸「错」⇒ 关态仍会命中；开态新判据不命中
    config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    try:
        r_off = iw._detect_complaint_correction(_Ctx(q))
    finally:
        config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    assert r_off is not None and r_off.get("status") == "complaint_correction"
    config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = True
    try:
        r_on = iw._detect_complaint_correction(_Ctx(q))
    finally:
        config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    assert r_on is None


def test_t03_open_complaint_same_session_uses_own_previous_turn():
    iw = _iw_for_complaint()
    iw._conversation_memory = [
        {"question": "A 会话问题", "answer_preview": "A 回答", "correlation_id": "a1", "session_id": "A"},
    ]
    config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = True
    try:
        r = iw._detect_complaint_correction(_Ctx("你答错了，重新回答", payload={"session_id": "A"}))
    finally:
        config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    assert r and r["status"] == "complaint_correction"
    assert r["prev_question"] == "A 会话问题"


def test_t04_open_complaint_other_session_empty_no_leak():
    iw = _iw_for_complaint()
    iw._conversation_memory = [
        {"question": "A 会话问题（另一会话）", "answer_preview": "A 回答",
         "correlation_id": "a1", "session_id": "A"},
    ]
    config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = True
    try:
        r = iw._detect_complaint_correction(_Ctx("你答错了，重新回答", payload={"session_id": "B"}))
    finally:
        config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    assert r and r["prev_question"] == ""
    assert "A 会话问题" not in str(r["answer"])
    assert "A 会话问题" not in str(iw.emits[-1][1].get("prev_question") or "")


def test_t05_open_complaint_missing_session_or_untagged_memory_empty():
    iw = _iw_for_complaint()
    iw._conversation_memory = [
        {"question": "无会话标识条目", "answer_preview": "答案", "correlation_id": "x1"},
    ]
    config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = True
    try:
        r = iw._detect_complaint_correction(_Ctx("你答错了", payload={"session_id": "A"}))
        r2 = iw._detect_complaint_correction(_Ctx("你答错了", payload={}))
    finally:
        config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    assert r["prev_question"] == "" and "无会话标识条目" not in str(r["answer"])
    assert r2["prev_question"] == ""


def test_t06_open_complaint_test_turn_isolated_from_real_session():
    iw = _iw_for_complaint()
    iw._conversation_memory = [
        {"question": "真实会话问题", "answer_preview": "真实回答",
         "correlation_id": "r1", "session_id": "S"},
    ]
    config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = True
    try:
        r = iw._detect_complaint_correction(
            _Ctx("你答错了", payload={"session_id": "S", "is_test": True}))
    finally:
        config.ENABLE_M49452_COMPLAINT_ROUTE_FIX = False
    assert r and r["prev_question"] == "" and "真实会话问题" not in str(r["answer"])


def test_t07_record_conversation_carries_session_id_and_last_turn():
    iw = _iw_for_complaint()
    iw._m387_entry_excluded = lambda entry, q="", cid="": False
    iw._ingest_identity_claims = lambda *a, **k: None
    iw._conversation_memory_lock = __import__("threading").Lock()
    iw._context_snapshot = None
    iw._max_conversation_memory = 30
    iw._m420_is_test_turn = lambda *a, **k: False
    iw._m422_is_test_turn = lambda *a, **k: False
    iw._m49452_cid_sessions = {"cid-s": "SESS-1"}
    iw._record_conversation("上一轮问题", "这是一段足够长的上一轮回答内容用于写入会话记忆测试", "小林", "knowledge", 0.8,
                            correlation_id="cid-s")
    assert iw._conversation_memory[-1]["session_id"] == "SESS-1"
    assert iw._m383_last_turn["session_id"] == "SESS-1"


def test_t08_direct_yield_switch_off_old_date_answers():
    iw = _mk_direct_iw()
    config.ENABLE_M49452_DIRECT_ANSWER_YIELD = False
    try:
        r = iw._m456_request_core(
            _Ctx("我今天挺累的，干了一天活",
                 payload={"strategy_context": {"qica_intent_type": "情感表达"}}), {})
    finally:
        config.ENABLE_M49452_DIRECT_ANSWER_YIELD = False
    assert r["status"] == "direct_answer" and "2026" in r["answer"]


def test_t09_direct_yield_open_emotion_and_thanks_yield_to_route():
    iw = _mk_direct_iw()
    config.ENABLE_M49452_DIRECT_ANSWER_YIELD = True
    try:
        for q, intent in (("我今天挺累的，干了一天活", "情感表达"),
                          ("谢谢你今天帮我", "请求帮助"),
                          ("😀😀今天心情不错😀", "情感问候")):
            iw.emits.clear()
            r = iw._m456_request_core(
                _Ctx(q, payload={"strategy_context": {"qica_intent_type": intent}}), {})
            assert r["status"] != "direct_answer", (q, r)
            assert not any(et == "inference.result" and pl.get("method") == "direct_answer"
                           for et, pl, _ in iw.emits)
    finally:
        config.ENABLE_M49452_DIRECT_ANSWER_YIELD = False


def test_t10_direct_yield_open_info_questions_still_date_and_unknown_fallback():
    iw = _mk_direct_iw()
    config.ENABLE_M49452_DIRECT_ANSWER_YIELD = True
    try:
        for q, intent in (("今天是几号，星期几？", "时间日程"),
                          ("现在几点？", "时间查询"),
                          ("今天是星期几", "")):
            r = iw._m456_request_core(
                _Ctx(q, payload={"strategy_context": {"qica_intent_type": intent}}), {})
            assert r["status"] == "direct_answer" and "2026" in r["answer"], (q, r)
        # 未知意图 + 明显情绪无时间词 → 保守让路；时间疑问句保持直答
        r2 = iw._m456_request_core(
            _Ctx("我今天挺累的", payload={"strategy_context": {}}), {})
        assert r2["status"] != "direct_answer"
        r3 = iw._m456_request_core(
            _Ctx("今天几号？", payload={"strategy_context": {}}), {})
        assert r3["status"] == "direct_answer"
    finally:
        config.ENABLE_M49452_DIRECT_ANSWER_YIELD = False
