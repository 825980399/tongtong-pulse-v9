# -*- coding: utf-8 -*-
"""493.459 对话质量小刀一：A173/A175/A177/A178/A180/A186 回归。"""
from __future__ import annotations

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
from nucleus.local_response_composer import compose, solve_age_arithmetic
from nucleus.self_index.fastpath import self_query_fastpath_explain
from organs.brain.PulseCortex import PulseCortex
from organs.brain.pulse_inner_world_knowledge import PulseInnerWorldKnowledgeMixin


class _Node:
    def __init__(self):
        self.value = "最近新增知识点的可读摘要内容"
        self.created_at = time.time() - 10
        self.human_read = "新增知识要点"
        self.keywords = ["知识"]
        self.importance = "B"


class _Pool:
    def query(self, **kw):
        return [_Node()]


class _KnowIW(PulseInnerWorldKnowledgeMixin):
    def __init__(self):
        self.node_pool = _Pool()
        self._cached_life_state = {"energy": 80, "emotion": "平静", "focus": 0.7}
        self.logs = []
        self._log = lambda lvl, msg, *a, **k: self.logs.append(str(msg))

    def _is_answerable_value(self, v):
        return True

    def _fallback_answer(self, q):
        return "兜底"

    def _identity_answer(self):
        return None

    def _read_life_state_for_answer(self):
        return None


def test_t01_a175_fastpath_explain_none_no_attributeerror():
    logs = []
    emits = []
    shadow_calls = []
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
    c.inner_world = None
    c._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: logs.append("ignored:" + str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._emit = lambda et, payload=None, **k: emits.append((et, payload or {}, k))
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._m49313_context_organ = lambda user=None: None
    c._m49313_context_organ = lambda user=None: None
    import nucleus.self_index.fastpath as fp
    old_explain = fp.self_query_fastpath_explain
    old_shadow = fp.record_self_query_shadow
    old_gray = fp.fastpath_gray_hit
    old_skip = fp.fastpath_should_skip
    try:
        fp.self_query_fastpath_explain = lambda q, user_name=None: None
        fp.record_self_query_shadow = lambda *a, **k: shadow_calls.append((a, k))
        fp.fastpath_gray_hit = lambda *a, **k: False
        fp.fastpath_should_skip = lambda q: False
        r = c._on_chat_message({
            "content": "帮我看看心脏", "user_name": "小林",
            "correlation_id": "cid-a175", "session_id": "sid-a175",
        })
    finally:
        fp.self_query_fastpath_explain = old_explain
        fp.record_self_query_shadow = old_shadow
        fp.fastpath_gray_hit = old_gray
        fp.fastpath_should_skip = old_skip
    assert isinstance(r, dict) and r.get("status") == "classifying", r
    assert shadow_calls == [], shadow_calls
    assert any("A175" in m for m in logs), logs
    assert not any("AttributeError" in m for m in logs), logs


def test_t02_a173_dialogue_reference_not_knowledge_window():
    while True:
        iw = _KnowIW()
        for q in ("你刚才说什么了？", "你刚才回答错了", "你刚才的回答是什么意思"):
            ans = iw._contemplative_reason(q)
            assert isinstance(ans, str) and ans, (q, ans)
            assert "新增" not in ans, (q, ans)
            assert "知识点" not in ans, (q, ans)
        # 明确学习/新增问句仍走原模板
        ans_learn = iw._contemplative_reason("刚才学了什么")
        assert ans_learn and ("新增了" in ans_learn and "知识点" in ans_learn), ans_learn
        ans_learn2 = iw._contemplative_reason("最近几天新增了什么")
        assert ans_learn2 and ("新增了" in ans_learn2 and "知识点" in ans_learn2), ans_learn2
        break


def test_t03_a178_age_arithmetic_not_hijacked_by_bare_year():
    q = "妈妈比爸爸小3岁，爸爸今年40岁，妈妈今年多大？"
    iw = _KnowIW()
    ans = iw._contemplative_reason(q)
    assert ans and "37" in ans, ans
    assert "现在是" not in ans, ans
    assert "2026 年" not in ans, ans
    r = compose(q, {})
    assert r["handled"] is True and r["capability"] == "age_arithmetic", r
    assert "37" in r["answer"] and "现在是" not in r["answer"]
    assert solve_age_arithmetic("爸爸比妈妈大3岁，妈妈今年37岁，爸爸今年多大？") == "爸爸今年40岁。"
    # 显式日期问句仍保留
    for q2 in ("今天日期是什么？", "今年是哪年", "现在几点了", "俺想问问今儿个几号了"):
        ans2 = iw._contemplative_reason(q2)
        assert ans2 and "现在是 " in ans2, (q2, ans2)
        assert "7" not in str(ans2 or "") or "年" in ans2 or "月" in ans2


def test_t04_a177_bare_words_not_fastpath_ambiguous():
    for q in ("我不确定答案对不对", "这个会话讲了什么", "这个路径对不对", "这个结构牢不牢"):
        r = self_query_fastpath_explain(q)
        ans = str((r or {}).get("answer") or "")
        assert (r or {}).get("action_id") not in (
            "ambiguous.clarify", "ambiguous.candidates", "anaphora.need_context"), (q, r)
        assert "候选：血管" not in ans, (q, ans)
        assert "请说明具体器官/模块" not in ans, (q, ans)
        assert "指代不够明确" not in ans, (q, ans)
    # 真自我查询正例不被误杀（仍走自我索引分支/给出真实信息）
    r_where = self_query_fastpath_explain("我的心脏在哪")
    assert r_where and r_where.get("action_id") == "organ.location", r_where
    for q in ("我的心脏负责什么", "系统里有哪些器官"):
        r = self_query_fastpath_explain(q)
        ans = str((r or {}).get("answer") or "")
        assert (r or {}).get("action_id") not in (
            "ambiguous.clarify", "ambiguous.candidates", "anaphora.need_context"), (q, r)
        assert "请说明具体器官/模块" not in ans, (q, ans)


def test_t05_a180_meta_dialog_knowledge_object_skipped_and_state_ok():
    iw = _KnowIW()
    assert iw._meta_dialog_answer("怎么判断两条知识是不是重复的？") is None
    assert iw._meta_dialog_answer("你怎么判断两条知识是不是重复的？") is None
    assert iw._meta_dialog_answer("是不是所有代码都要有注释") is None
    for q in ("你觉得我现在的状态正常吗", "你对我的状态有没有建议", "你觉得我是不是很累"):
        assert iw._meta_dialog_answer(q) is None, q
    for q in ("你现在稳定吗", "你的回复是不是有些不稳定", "你是不是都很累"):
        ans = iw._meta_dialog_answer(q)
        assert ans and "我没法自评" in ans, (q, ans)
        assert "数据读不到" not in ans, (q, ans)


def test_t06_a186_comfort_generic_and_summary_compression():
    for q in ("最近压力好大", "我今天好累"):
        r = compose(q, {})
        assert r["handled"] is True and r["capability"] == "comfort", (q, r)
        ans = r["answer"]
        assert "批评" not in ans and "被领导" not in ans, (q, ans)
        assert "现在是" not in ans and "2026" not in ans, (q, ans)
        assert any(k in ans for k in ("累", "压力", "听")), (q, ans)
    r_ask = compose("你能安慰我一下吗？", {})
    assert r_ask["handled"] and "当然可以" in r_ask["answer"]
    r_crit = compose("我今天被领导批评了，心里挺难受的", {})
    assert r_crit["handled"] and "批评" in r_crit["answer"] and "陪" in r_crit["answer"]
    r_short = compose("请用一句话概括：坚持就是胜利", {})
    assert r_short["handled"] and r_short["capability"] == "summarize_one_sentence"
    assert "坚持" in r_short["answer"] and "胜利" in r_short["answer"]
    assert "请用一句话概括" not in r_short["answer"] and len(r_short["answer"]) <= 40
    assert "就能取得" not in r_short["answer"]
    long_payload = "曈曈PulseNet是一个多器官脉冲式AI系统，" * 5
    r_mid = compose("请用一句话概括：曈曈PulseNet是一个多器官脉冲式AI系统。", {})
    assert r_mid["handled"] and "请用一句话概括" not in r_mid["answer"]
    assert "曈曈PulseNet" in r_mid["answer"] and "多器官" in r_mid["answer"]
    assert len(r_mid["answer"]) <= 40 and "就能取得" not in r_mid["answer"]
    # 补正：谚语/比喻不得被“就是→就能取得”改坏，保留主旨关键词
    aphorisms = {
        "失败就是成功之母": ("失败", "成功之母"),
        "时间就是金钱": ("时间", "金钱"),
        "团结就是力量": ("团结", "力量"),
        "读书就是和智者对话": ("读书", "智者", "对话"),
    }
    for q, kws in aphorisms.items():
        rr = compose("请用一句话概括：" + q, {})
        assert rr["handled"] and rr["capability"] == "summarize_one_sentence", (q, rr)
        ans = rr["answer"]
        assert "就能取得" not in ans and "请用一句话概括" not in ans, (q, ans)
        assert len(ans) <= 40, (q, ans)
        for kw in kws:
            assert kw in ans, (q, kw, ans)
    r_long = compose("请用一句话概括：" + long_payload, {})
    assert r_long["handled"]
    assert "内容加工请求" in r_long["answer"] and "还不能可靠完成" in r_long["answer"]
    assert "请用一句话概括" not in r_long["answer"]
    assert len(r_long["answer"]) < len(long_payload)
