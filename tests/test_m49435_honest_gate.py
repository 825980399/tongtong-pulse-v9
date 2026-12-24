# -*- coding: utf-8 -*-
"""★493.435 A164 表达层四元组只读埋点 + 检索证据生产者（S1-S2，只埋点零行为变化）。

覆盖洞鉴 §2.5 T01/T02/T03/T04/T06/T07/T08/T09（另加 T05/T10 预留观察）。
开关默认全 False；仅当 HONEST_GATE=True 时只写 trace 字段，任何情况不改答复文本。
"""
from __future__ import annotations

import logging
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import honest_quad as HQ
from nucleus.const import InferenceEvent
from base.BasePulseOrgan import BasePulseOrgan
from organs.brain.PulseInnerWorld import PulseInnerWorld as IW


def _iw_emit_capture(monkeypatch):
    captured = []

    def _fake_base(self, event_type, payload=None, target_organ="",
                   priority=5, ttl_ns=5_000_000_000, layer="L1"):
        captured.append((event_type, payload))
        return "pulse:capped"

    monkeypatch.setattr(BasePulseOrgan, "_emit", _fake_base)
    iw = IW.__new__(IW)
    iw._sanitize_answer = lambda x: x
    iw._is_pure_inference_output = lambda m: False
    return iw, captured


def test_t01_switches_off_emit_and_trace_fields_unchanged(monkeypatch):
    assert config.ENABLE_M49433_HONEST_GATE is False
    assert config.M49433_HONEST_GATE_ENFORCE is False
    assert config.ENABLE_M49433_QUAD_BRIEF is False
    iw, cap = _iw_emit_capture(monkeypatch)
    # 开关全关：真实 _emit 不改文本/payload，不新增 would_rewrite/honest_reason/evidence
    answer = "总体来看，首先A其次B"
    payload = {"question": "为什么", "answer": answer, "method": "deep_think",
               "confidence": 0.5, "correlation_id": "cid-t01"}
    iw._emit(InferenceEvent.RESULT, payload)
    assert len(cap) == 1
    _ev, _p = cap[0]
    assert _p is payload and _p.get("answer") == answer
    assert "would_rewrite" not in _p and "honest_reason" not in _p
    assert "final_answer_evidence_list" not in _p
    assert iw._m49433_honest_trace_fields(answer="总体来看，首先A", evidence_list=[],
                                           method="deep_think") == {}


def test_t02_evidence_present_normal_answer_would_rewrite_false(monkeypatch):
    ev = ["n1|local_knowledge_retrieve|/知识/测试|1.0"]
    wr, why = HQ._m49433_would_rewrite(answer="这是有依据的正常答案。", evidence_list=ev,
                                       method="knowledge")
    assert wr is False and why == "evidence_present", (wr, why)
    q = HQ.build_honest_quad("知识查询", 0.8, ev, "local_knowledge_retrieve", None)
    assert "Y" in q and "我查到的是" in q["Y"] and "来源=" in q["Y"]
    assert "W" in q and "local_knowledge_retrieve" in q["W"]
    # 开关开 + 真实 _emit：保留原证据清单，不改答文，只写 trace 字段
    monkeypatch.setattr(config, "ENABLE_M49433_HONEST_GATE", True, raising=False)
    iw, cap = _iw_emit_capture(monkeypatch)
    ans = "这是有依据的正常答案。"
    payload = {"question": "知识查询问题", "answer": ans, "method": "knowledge",
               "confidence": 0.7, "final_answer_evidence_list": ev,
               "correlation_id": "cid-t02"}
    iw._emit(InferenceEvent.RESULT, payload)
    _ev, _p = cap[0]
    assert _p["answer"] == ans and _p["final_answer_evidence_list"] == ev
    assert _p["would_rewrite"] is False and _p["honest_reason"] == "evidence_present"


def test_t03_no_evidence_analysis_style_would_rewrite_true_text_unchanged(monkeypatch):
    ans = "总体来看，首先这是分析，其次这是排比。"
    wr, why = HQ._m49433_would_rewrite(answer=ans, evidence_list=[], method="deep_think")
    assert wr is True and why == "evidence_missing", (wr, why)
    q = HQ.build_honest_quad("深度分析", 0.8, [], None, "evidence_missing")
    assert "Y" not in q and q["Y"] == ""
    _txt = HQ.render_honest_quad(q)
    assert "我查到的是" not in _txt and "我不确定的是：evidence_missing" in _txt
    # 开关开：真实 _emit 只写 trace 字段，文本逐字不变（不实现文本改写）
    monkeypatch.setattr(config, "ENABLE_M49433_HONEST_GATE", True, raising=False)
    monkeypatch.setattr(config, "M49433_HONEST_GATE_ENFORCE", True, raising=False)
    iw, cap = _iw_emit_capture(monkeypatch)
    payload = {"question": "分析一下", "answer": ans, "method": "deep_think",
               "confidence": 0.5, "correlation_id": "cid-t03"}
    iw._emit(InferenceEvent.RESULT, payload)
    _ev, _p = cap[0]
    assert _p["answer"] == ans
    assert _p["would_rewrite"] is True and _p["honest_reason"] == "evidence_missing"


def test_t04_pure_time_whitelist_no_rewrite():
    wr, why = HQ._m49433_would_rewrite(answer="现在是 2026 年 12 月 24 日 10:00。",
                                       evidence_list=[], method="", question="现在几点")
    assert wr is False and why == "whitelist_time", (wr, why)
    wr2, _ = HQ._m49433_would_rewrite(answer="今天是星期四。", evidence_list=[],
                                      method="direct_answer", question="今天星期几")
    assert wr2 is False
    assert HQ.is_pure_time_question("今天几号") is True
    assert HQ.is_pure_time_question("现在几点") is True
    assert HQ.is_pure_time_question("帮我搜索郑州天气") is False


def test_t05_self_report_existing_five_evidence_preserved(monkeypatch):
    ev = [f"ev{i}|self_awareness|/自我|{i}.0" for i in range(5)]
    monkeypatch.setattr(config, "ENABLE_M49433_HONEST_GATE", True, raising=False)
    iw, cap = _iw_emit_capture(monkeypatch)
    ans = "自省报告：发现 1 个问题，证据充分。"
    payload = {"question": "自审", "answer": ans, "method": "self_report",
               "confidence": 0.82, "final_answer_evidence_list": ev,
               "correlation_id": "cid-t05"}
    iw._emit(InferenceEvent.RESULT, payload)
    _ev, _p = cap[0]
    assert _p["final_answer_evidence_list"] == ev and len(_p["final_answer_evidence_list"]) == 5
    assert _p["answer"] == ans and _p["would_rewrite"] is False


def test_t06_already_honest_denial_no_rewrite():
    for ans in ("我没查到相关信息。", "我不确定，不能编。", "暂时没有找到相关内容。"):
        wr, why = HQ._m49433_would_rewrite(answer=ans, evidence_list=[], method="qica_knowledge")
        assert wr is False and why == "already_honest", (ans, wr, why)


def test_t07_invalid_gap_enum_falls_back_scope_unclear_and_warns(caplog):
    with caplog.at_level(logging.WARNING):
        q = HQ.build_honest_quad("知识查询", 0.5, ["ev|src|/p|1"], "local_knowledge_retrieve",
                                 "非法自由文本缺口")
    assert "scope_unclear" in q["Z"], q
    assert "非法自由文本缺口" not in q["Z"]
    assert any("M49433" in r.getMessage() and "scope_unclear" in r.getMessage()
               for r in caplog.records), [r.getMessage() for r in caplog.records]
    assert HQ.normalize_gap("evidence_missing") == "evidence_missing"


def test_t08_w_without_capability_uses_fixed_phrase():
    q = HQ.build_honest_quad("子代理任务", 0.8, [], None, "cannot_execute")
    assert "W" in q and HQ.NO_CAPABILITY_TEXT in q["W"]
    assert q["W"] == f"我建议下一步：{HQ.NO_CAPABILITY_TEXT}"
    q2 = HQ.build_honest_quad("知识查询", 0.8, [], "unsupported", "cannot_execute")
    assert q2["W"] == f"我建议下一步：{HQ.NO_CAPABILITY_TEXT}"
    q3 = HQ.build_honest_quad("知识查询", 0.8, [], "local_knowledge_retrieve", "evidence_missing")
    assert q3["W"].endswith("local_knowledge_retrieve")


def test_t09_quad_segment_and_total_length_bounds():
    long_intent = "长" * 300
    long_ev = ["证据" * 200, "第二段" * 200, "第三段" * 200]
    q = HQ.build_honest_quad(long_intent, 0.99, long_ev, "local_knowledge_retrieve",
                             "evidence_missing")
    for _k in ("X", "Y", "Z", "W"):
        assert len(q[_k]) <= 120, (_k, len(q[_k]))
    _txt = HQ.render_honest_quad(q)
    assert len(_txt) <= 400, len(_txt)
    assert sum(len(q[_k]) for _k in ("X", "Y", "Z", "W")) <= 400
    # R5 禁用分析腔词（无排比/综上等）
    for _bad in ("总体来看", "值得注意的是", "综上所述", "首先", "其次", "综上"):
        assert _bad not in _txt
    # 空 caps / 无证据时 Y 段省略但 X/Z/W 仍合法
    q2 = HQ.build_honest_quad("一般对话", 0.3, [], None, "scope_unclear")
    assert "Y" not in q2 and sum(len(q2.get(k, "")) for k in ("X", "Z", "W")) <= 400


def test_t10_quad_brief_switch_present_but_not_replacing_brief(monkeypatch):
    assert config.ENABLE_M49433_QUAD_BRIEF is False
    # 本批只留开关，不实现替换；既有 _m271_build_delegate_brief 行为不改
    iw = IW.__new__(IW)
    iw.node_pool = None
    ctx = type("_Ctx", (), {"question": "为什么", "correlation_id": "cid-qbrief"})()
    monkeypatch.setattr(config, "ENABLE_M49433_QUAD_BRIEF", True, raising=False)
    brief = iw._m271_build_delegate_brief(ctx, local_candidate="本地候选")
    assert "我的初步理解：本地候选" in brief and "问句原文：为什么" in brief


def test_t11_knowledge_evidence_producer_gated_and_bounded(monkeypatch):
    from types import SimpleNamespace
    iw = IW.__new__(IW)
    # 开关关：零新增字段
    assert iw._m49433_emit_fields(answer="知识答案", method="knowledge",
                                   question="查天气") == {}
    monkeypatch.setattr(config, "ENABLE_M49433_HONEST_GATE", True, raising=False)
    _nodes = [SimpleNamespace(node_id=f"node:{i}", space_path=f"/知识/测试{i}",
                              timestamp=float(i), source="local_knowledge_retrieve")
              for i in range(8)]
    _fields = iw._m49433_emit_fields(answer="郑州今天多云。", method="knowledge",
                                     question="郑州今天天气", nodes=_nodes)
    _ev = _fields["final_answer_evidence_list"]
    assert 1 <= len(_ev) <= 5, _ev
    assert all(len(x) <= 160 and x.count("|") == 3 for x in _ev), _ev
    assert _ev[0].startswith("node:0|"), _ev
    assert _fields["would_rewrite"] is False
    # 无节点命中：仍从检索答案补非空证据（仅检索命中时，不拦截）
    _fields2 = iw._m49433_emit_fields(answer="检索命中后的答案。", method="qica_knowledge",
                                      question="请说明检索结果", nodes=[])
    assert _fields2.get("final_answer_evidence_list"), _fields2
    assert all(len(x) <= 160 and x.count("|") == 3
               for x in _fields2["final_answer_evidence_list"])
    # 非检索方法不补证据（仅在 trace 记录判定）
    _fields3 = iw._m49433_emit_fields(answer="普通对话", method="meta_dialog",
                                      question="你好", nodes=[])
    assert "final_answer_evidence_list" not in _fields3
    assert "would_rewrite" in _fields3
