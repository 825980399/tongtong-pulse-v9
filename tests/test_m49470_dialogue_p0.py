# -*- coding: utf-8 -*-
"""★493.470 对话 P0 止血（L01–L06）单元测试（全部 tmp/内存隔离，不写生产 data/logs）。"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
import nucleus.self_index.fastpath as FP
from nucleus.const import BondingEvent, ChatEvent, HormonesEvent
from nucleus.self_index.fastpath import (
    _find_organ,
    _m49470_answer_responsibility,
    m49470_fastpath_output_gate,
    m49470_remediation_stats,
    self_query_fastpath_explain,
)
from nucleus.self_index.store import SelfIndexStore
from organs.brain.PulseCortex import PulseCortex
from organs.brain.PulseReflection import PulseReflection
from organs.endocrine.PulseHormones import PulseHormones


def _organs():
    return (SelfIndexStore().organs_runtime() or {}).get("organs", []) or []


# ================================================================ L01
def test_l01_status_first_char_not_hit():
    for q in ("我能不能问你一个问题", "能不能帮我看看",
              "那你用你的状态检查模块，是不是就能拿到准确数据了？"):
        ex = self_query_fastpath_explain(q)
        assert ex.get("action_id") != "organ.status", (q, ex)
        assert ex.get("organ") != "能量代谢", (q, ex)
        assert "能量代谢" not in str(ex.get("answer") or ""), (q, ex)
    ex_ok = self_query_fastpath_explain("能量代谢现在的运行状态怎么样？")
    assert ex_ok.get("action_id") == "organ.status", ex_ok
    assert ex_ok.get("organ") == "能量代谢", ex_ok
    assert "能量代谢" in str(ex_ok.get("answer") or "")


# ================================================================ L02
def test_l02_ascii_token_not_substring_path():
    _os = _organs()
    assert _find_organ(_os, "ALL") is None
    assert _find_organ(_os, "all") is None
    assert _find_organ(_os, "pulse_global_learner") is None
    assert _find_organ(_os, "organs/core/PulseGlobalLearner.py") is None
    _hit = _find_organ(_os, "全局学习器")
    assert _hit and _hit.get("name") == "全局学习器"
    _hit2 = _find_organ(_os, "PulseGlobalLearner")
    assert _hit2 and _hit2.get("name") == "全局学习器"
    _q = ("还有就是你不知道的问题，你可以用你的协助者ALL还有浏览器进行搜索，"
          "然后帮助你自己进行学习，你看这个建议怎么样？")
    ex = self_query_fastpath_explain(_q)
    assert ex.get("action_id") != "organ.location", ex
    assert "全局学习器" not in str(ex.get("answer") or ""), ex
    ex_pos = self_query_fastpath_explain("全局学习器在哪？")
    assert ex_pos.get("action_id") == "organ.location", ex_pos
    assert "全局学习器" in str(ex_pos.get("answer") or "")


# ================================================================ L03
def test_l03_responsibility_direct_answer(monkeypatch):
    monkeypatch.setattr(config, "M49470_SELF_INDEX_RESPONSIBILITY", True, raising=False)
    ex = self_query_fastpath_explain("全局学习器的主要职责是什么？")
    assert ex.get("action_id") in ("organ.responsibility", "module.responsibility"), ex
    _ans = str(ex.get("answer") or "")
    assert _ans and "PulseGlobalLearner.py" in _ans and "职责" in _ans, _ans
    assert "没有可靠的知识" not in _ans
    # 未知对象不抢答
    ex_unknown = self_query_fastpath_explain("神秘装置Zeta的主要职责是什么？")
    assert ex_unknown.get("action_id") != "organ.responsibility", ex_unknown
    assert ex_unknown.get("action_id") != "module.responsibility", ex_unknown
    # 描述为空不编造
    _fake_organs = [{"name": "空描述测试器官", "file": "organs/nonexistent_xyz.py", "desc": ""}]
    assert _m49470_answer_responsibility(
        "空描述测试器官的主要职责是什么？", _fake_organs, {}) is None
    # 开关关闭时不得走新职责直答
    monkeypatch.setattr(config, "M49470_SELF_INDEX_RESPONSIBILITY", False, raising=False)
    ex_off = self_query_fastpath_explain("全局学习器的主要职责是什么？")
    assert ex_off.get("action_id") not in ("organ.responsibility", "module.responsibility")


# ================================================================ L04
def test_l04_gate_shadow_and_active(monkeypatch):
    _avoid = "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。"
    _verify = {"relevance_score": 0.1, "needs_verification": True}
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "shadow", raising=False)
    _before = m49470_remediation_stats()["counts"]["shadow"]
    res = m49470_fastpath_output_gate("光合作用是什么？", _avoid, verify=_verify)
    assert res["low"] is True and res["avoidance"] is True
    assert res["block_original"] is False and res["replacement"] is None
    assert res["planned"] == "clarify_or_main_chain"
    assert m49470_remediation_stats()["counts"]["shadow"] >= _before + 1

    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "on", raising=False)
    res_on = m49470_fastpath_output_gate("光合作用是什么？", _avoid, verify=_verify)
    assert res_on["block_original"] is True and res_on["planned"] == "clarify"
    assert res_on["replacement"] and res_on["replacement"] != _avoid
    assert "没有可靠的知识" not in res_on["replacement"]

    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "main_chain", raising=False)
    res_main = m49470_fastpath_output_gate("光合作用是什么？", _avoid, verify=_verify)
    assert res_main["block_original"] is True and res_main["planned"] == "main_chain"
    assert res_main["replacement"] is None

    # 正常有效回答不被误拦
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "on", raising=False)
    _good = "能量代谢 的运行状态：结论：负载不高（无锁等待记录）；系统四层背压 正常。"
    res_good = m49470_fastpath_output_gate(
        "能量代谢现在的运行状态怎么样？", _good,
        verify={"relevance_score": 0.9, "needs_verification": False})
    assert res_good["low"] is False and res_good["block_original"] is False


def _cortex_stub():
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
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: c.logs.append("ignored:" + str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c.emits = []
    c._emit = lambda et, payload=None, **k: c.emits.append((et, dict(payload or {}), k))
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._m49313_context_organ = lambda user=None: None
    return c


def test_l04_fastpath_speaks_only_after_verify_and_active_remediation(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M493_SELF_QUERY_FASTPATH", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4937_SELF_QUERY_SHADOW", False, raising=False)
    monkeypatch.setattr(FP, "record_self_query_shadow", lambda *a, **k: None)
    monkeypatch.setattr(FP, "fastpath_should_skip", lambda q: False)
    monkeypatch.setattr(FP, "fastpath_gray_hit", lambda *a, **k: False)
    _calls = {"n": 0}
    _orig_verify = PulseCortex._verify_output_relevance

    def _spy_verify(self, q, a, method=""):
        _calls["n"] += 1
        return _orig_verify(self, q, a, method)

    monkeypatch.setattr(PulseCortex, "_verify_output_relevance", _spy_verify)
    monkeypatch.setattr(
        FP, "self_query_fastpath_explain",
        lambda q, user_name=None: {
            "answer": "全局学习器 在代码路径 organs/core/PulseGlobalLearner.py，主要负责 核心层类、非核心器官。",
            "action_id": "organ.location", "confidence": 0.9})
    c = _cortex_stub()
    r = c._on_chat_message({
        "content": "全局学习器在哪？", "user_name": "小林",
        "correlation_id": "cid-m49470-fp1", "session_id": "sid-m49470",
    })
    assert r.get("status") == "self_index_fastpath", r
    assert _calls["n"] == 1, _calls
    _spoke = [p for _et, p, _k in c.emits if p.get("reasoning_path") == "self_query_fastpath"]
    assert _spoke and "PulseGlobalLearner.py" in str(_spoke[-1].get("content") or "")

    # 显式开启补救：回避型回答不得原样外发
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "on", raising=False)
    _avoid = "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。"
    monkeypatch.setattr(
        FP, "self_query_fastpath_explain",
        lambda q, user_name=None: {
            "answer": _avoid, "action_id": "social.greeting", "confidence": 0.8})
    _calls["n"] = 0
    c2 = _cortex_stub()
    r2 = c2._on_chat_message({
        "content": "这个方案为什么可行？", "user_name": "小林",
        "correlation_id": "cid-m49470-fp2", "session_id": "sid-m49470",
    })
    assert r2.get("status") == "self_index_fastpath_remediation", r2
    assert _calls["n"] == 1, _calls
    _spoke2 = [p for _et, p, _k in c2.emits
               if p.get("reasoning_path") == "self_query_fastpath_remediation"]
    assert _spoke2, c2.emits
    _txt2 = str(_spoke2[-1].get("content") or "")
    assert _txt2 and _txt2 != _avoid and "没有可靠的知识" not in _txt2


# ================================================================ L04 补正：离线本地索引外发口
def _classify_stub(_route_obj):
    c = PulseCortex.__new__(PulseCortex)
    c._pending_messages = {"cid-m49470-route": {
        "content": "胃在哪", "user_name": "小林"}}
    c.emits = []
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: c.logs.append("ignored:" + str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._emit = lambda et, payload=None, **k: c.emits.append((et, dict(payload or {}), k))
    c._map_qica_result_to_intent_detail = lambda *a, **k: {
        "qica_intent_mapped": "知识查询", "mapping_fallback": False}
    c._m426_keywords = lambda text: []
    c._m49391_build_trace_fields = lambda *a, **k: {}
    c._m4939_organ_route = lambda payload, content, fn: dict(_route_obj)
    c._route_by_intent = lambda *a, **k: {"status": "fallback_sentinel"}
    return c


def test_l04_offline_local_route_goes_through_verify_and_remediation(monkeypatch):
    from nucleus.self_index import offline_local as _OL
    monkeypatch.setattr(config, "ENABLE_M4939_OFFLINE_LOCAL", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4939_ORGAN_ROUTE", True, raising=False)
    monkeypatch.setattr(_OL, "offline_active", lambda: True)
    monkeypatch.setattr("nucleus.dialogue_process_trace.begin", lambda *a, **k: None)
    monkeypatch.setattr("nucleus.dialogue_process_trace.stamp", lambda *a, **k: None)
    _calls = {"n": 0}
    _orig_verify = PulseCortex._verify_output_relevance

    def _spy_verify(self, q, a, method=""):
        _calls["n"] += 1
        return _orig_verify(self, q, a, method)

    monkeypatch.setattr(PulseCortex, "_verify_output_relevance", _spy_verify)

    # ① 默认 shadow：正常直答保持原 self_index_local 行为，且先过输出验证
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "shadow", raising=False)
    _route_ok = {
        "content": "[本地索引·实时] 胃 在代码路径 organs/body/PulseStomach.py，主要负责 身体层类、非核心器官。",
        "reasoning_path": "self_index",
        "status": "self_index_local",
        "organ": "胃",
    }
    c = _classify_stub(_route_ok)
    r = c._on_classify_result({
        "correlation_id": "cid-m49470-route", "intent_type": "自我查询"})
    assert r.get("status") == "self_index_local" and r.get("answered") is True, r
    assert _calls["n"] >= 1, _calls
    _spoke = [p for _et, p, _k in c.emits if p.get("reasoning_path") == "self_index"]
    assert _spoke and str(_spoke[-1].get("content") or "").startswith("[本地索引·实时]"), c.emits

    # ② 显式开启 active：回避型回答不得原样外发，走确定性澄清
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "on", raising=False)
    _avoid = "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。"
    _route_avoid = {
        "content": "[本地索引·实时] " + _avoid,
        "reasoning_path": "self_index",
        "status": "self_index_local",
        "organ": "胃",
    }
    c2 = _classify_stub(_route_avoid)
    _calls["n"] = 0
    r2 = c2._on_classify_result({
        "correlation_id": "cid-m49470-route", "intent_type": "自我查询"})
    assert r2.get("status") == "self_index_local", r2
    assert _calls["n"] >= 1, _calls
    _spoke2 = [p for _et, p, _k in c2.emits
               if p.get("reasoning_path") == "self_index_remediation"]
    assert _spoke2, c2.emits
    _txt2 = str(_spoke2[-1].get("content") or "")
    assert _txt2 and _avoid not in _txt2 and "没有可靠的知识" not in _txt2, _txt2

    # ③ main_chain：不 emit 原答案，安全回落原主链
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "main_chain", raising=False)
    c3 = _classify_stub(_route_avoid)
    r3 = c3._on_classify_result({
        "correlation_id": "cid-m49470-route", "intent_type": "自我查询"})
    assert r3.get("status") == "fallback_sentinel", r3
    assert not any(p.get("reasoning_path") in ("self_index", "self_index_remediation")
                   for _et, p, _k in c3.emits), c3.emits
    assert not any("没有可靠的知识" in str(p.get("content") or "")
                   for _et, p, _k in c3.emits), c3.emits

    # ④ 闸异常：fail-closed 不 emit 原答案，交回原链路
    def _gate_boom(*a, **k):
        raise RuntimeError("gate boom simulated")

    monkeypatch.setattr(FP, "m49470_fastpath_output_gate", _gate_boom)
    monkeypatch.setattr(config, "M49470_RELEVANCE_REMEDIATION", "shadow", raising=False)
    c4 = _classify_stub(_route_ok)
    r4 = c4._on_classify_result({
        "correlation_id": "cid-m49470-route", "intent_type": "自我查询"})
    assert r4.get("status") == "fallback_sentinel", r4
    assert not any(p.get("reasoning_path") in ("self_index", "self_index_remediation")
                   for _et, p, _k in c4.emits), c4.emits


# ================================================================ L05
class _NodePool:
    def __init__(self):
        self.nodes = []

    def add(self, node):
        self.nodes.append(node)
        return getattr(node, "node_id", "")


def _mk_reflection():
    pr = PulseReflection.__new__(PulseReflection)
    pr._domain_keywords = {"身份": ["是谁", "身份"], "知识": ["怎么", "如何", "为什么"], "通用": []}
    pr._lock = threading.Lock()
    pr._recent_reflections = []
    pr.info_field = None
    pr.pulse_core = None
    pr.experience_pool = None
    pr.node_pool = _NodePool()
    pr._log = lambda *a, **k: None
    return pr


def test_l05_result_based_quality_score():
    pr = _mk_reflection()
    _bad_cases = [
        ("光合作用是什么？", "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。", "rule_match"),
        ("光合作用是什么？", "我叫任宥曈，由多器官组成的脉冲式自我系统。[综合] 继续刚才的话题——", "rule_match"),
        ("光合作用是什么？", "今天天气真好，适合出去散步。", "rule_match"),
        ("你回答错了，重说", "光合作用是把光能转化为化学能。", "rule_match"),
    ]
    for _q, _a, _rp in _bad_cases:
        pr.node_pool = _NodePool()
        res = pr._analyze_interaction({
            "user_input": _q, "response": _a, "reasoning_path": _rp, "user_name": "小林"})
        assert res["quality_score"] < 0.5, (_q, _a, res)
        assert res["low_quality"] is True, (_q, _a, res)
        assert res.get("outcome") == "failure", (_q, _a, res)
        assert res["has_issues"] is True
        _vals = [str(getattr(n, "value", "")) for n in pr.node_pool.nodes]
        assert _vals and all("复盘成功经验" not in v for v in _vals), _vals

    pr.node_pool = _NodePool()
    good = pr._analyze_interaction({
        "user_input": "光合作用是什么？",
        "response": "光合作用是绿色植物利用光能把二氧化碳和水合成有机物并释放氧气的过程。",
        "reasoning_path": "rule_match", "user_name": "小林"})
    assert good["quality_score"] >= 0.8 and not good["low_quality"], good
    assert good["outcome"] == "success", good
    _vals = [str(getattr(n, "value", "")) for n in pr.node_pool.nodes]
    assert _vals and any("复盘成功经验" in v for v in _vals), _vals

    # 质量=1.0 不再出现在失败轮；空 response 仍跳过/无效
    empty = pr._analyze_interaction({
        "user_input": "你是谁", "response": "   ",
        "reasoning_path": "unknown", "user_name": "小林"})
    assert empty.get("invalid") is True and empty["quality_score"] == 0.0
    assert pr._calculate_quality_score([], user_input="你回答错了", response="好的") < 0.5


# ================================================================ L06
def _mk_hormones():
    h = PulseHormones("激素")
    logs = []
    emits = []
    h._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    h._emit = lambda et, payload=None, **k: emits.append((et, dict(payload or {})))
    h._write_emotion_log = lambda *a, **k: None
    h.logs = logs
    h.emits = emits
    return h


def _events_of(h, ev_type):
    return [p for et, p in h.emits if et == ev_type]


def test_l06_emotion_attribution_negative_and_double_bei():
    # 正例：谢谢 → 可记录羁绊，双被修复，日志含命中词
    h = _mk_hormones()
    attr = h._attribute_emotion_cause("谢谢你", "感激", "小林")
    assert attr["cause_type"] == "社交情感", attr
    assert attr["cause_detail"] == "因为被小林感谢", attr
    assert "被小林被" not in attr["cause_detail"]
    r = h.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "谢谢你，小林", "user_name": "小林",
        "correlation_id": "ctx:real:m49470_l06_pos"}})
    assert isinstance(r, dict) and r.get("status") != "ignored_test"
    _bond = _events_of(h, BondingEvent.RECORD)
    assert _bond, h.emits
    assert "被小林被" not in str(_bond[-1].get("event") or "")
    assert any("[493.470][L06][情绪归因]" in m and "谢谢" in m for _lv, m in h.logs), h.logs

    # 反例：质疑/批评/否定句不得判感谢/喜悦增强/羁绊记录
    for _txt in ("你回答错了", "为什么又答错了", "这个不对", "辛苦你解释清楚"):
        h2 = _mk_hormones()
        attr2 = h2._attribute_emotion_cause(_txt, "中性", "小林")
        assert attr2.get("cause_type") != "社交情感", (_txt, attr2)
        assert "感谢" not in str(attr2.get("cause_detail") or ""), (_txt, attr2)
        r2 = h2.on_pulse({"event_type": HormonesEvent.DETECT, "payload": {
            "content": _txt, "user_name": "小林",
            "correlation_id": "ctx:real:m49470_l06_neg"}})
        assert isinstance(r2, dict), (_txt, r2)
        assert not _events_of(h2, BondingEvent.RECORD), (_txt, h2.emits)
        assert r2.get("emotion") not in ("喜悦", "感激", "自豪", "满足", "怀念"), (_txt, r2)
        assert any("[493.470][L06][情绪归因]" in m for _lv, m in h2.logs), (_txt, h2.logs)

    # is_test 不写状态（A163 隔离保持）
    h3 = _mk_hormones()
    before = (list(h3._emotion_timeline), list(h3._emotion_history), dict(h3._social_memory))
    r3 = h3.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "谢谢你", "user_name": "小林",
        "correlation_id": "ctx:web:m49470_l06_test", "is_test": True}})
    assert r3 == {"status": "ignored_test"}, r3
    after = (list(h3._emotion_timeline), list(h3._emotion_history), dict(h3._social_memory))
    assert after == before
    assert not h3.emits
