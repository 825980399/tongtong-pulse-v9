# -*- coding: utf-8 -*-
"""★493.446 A164 G1：低 margin 澄清帧标记（开关默认关；只标记不改终答）。"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import action_dispatcher as AD
from nucleus import capability_plan as CP
from nucleus import semantic_frame_v2 as SF
from nucleus.const import QICAEvent
from nucleus.qica import IntentChannels as IC
from nucleus.qica.IntentChannels import ALL_INTENTS
from organs.brain import PulseSemanticComprehension as PSM


def _cls(**over):
    d = {"intent_type": "时间查询", "suggested_method": "knowledge_retrieve",
         "knowledge_paths": ["/知识"], "confidence": 0.5,
         "semantic_mapping_version": "v1_20261219"}
    d.update(over)
    return d


def _mk_frame(classification, *, schema=None, **kw):
    args = {"raw_text": "明天会下雨吗", "cid": "cid-446",
            "classification": classification, "now": 1790000000.0}
    if schema == "v21":
        args.update({
            "schema_version": SF.SCHEMA_VERSION_V21,
            "goal_action": "dialogue_state_query",
            "slots": {k: "" for k in SF.SLOT_KEYS},
            "intent": {"qica_raw": "时间查询", "mapped": "状态",
                       "route_key_8": "状态", "source": "local"},
            "executor": {"capability_id": "dialogue_state_query",
                         "provider": "dialogue_state_view:build",
                         "mode": "read", "read_only": True},
            "confidences": {"intent_confidence": 0.5, "evidence_confidence": 0.0,
                            "execution_confidence": 0.0},
            "uncertainties": [],
        })
    args.update(kw)
    return SF.build_semantic_frame(**args)


def _mk_psm(local_result, *, conf=0.8):
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s.emits = []
    s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: dict(local_result)
    s._calculate_confidence = lambda *a, **k: conf
    s._call_llm_for_semantics = lambda *a, **k: None
    s._m337_override_allowed = lambda *a, **k: (True, "stub_ok")
    s.lung = None
    return s


def _classify(s, cid):
    r = s._on_semantic_classify({"content": "明天会下雨吗", "user_name": "小林",
                                 "correlation_id": cid})
    p = [x[1] for x in s.emits if x[0] == QICAEvent.CLASSIFY_RESULT][-1]
    return r, p


# ================================================================ T01
def test_t01_switch_default_off_zero_change(monkeypatch):
    assert config.ENABLE_M49446_LOW_MARGIN_CLARIFY is False
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", False,
                        raising=False)
    f = _mk_frame(_cls(low_margin=True, second_intent="天气查询"))
    assert f["needs_clarification"] is False
    assert "clarification_question" not in f
    assert SF.validate_semantic_frame(f) == (True, "")
    # 高 margin（开关开）也不标记
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", True,
                        raising=False)
    f2 = _mk_frame(_cls(low_margin=False, second_intent="天气查询"))
    assert f2["needs_clarification"] is False
    assert "clarification_question" not in f2
    assert SF.validate_semantic_frame(f2) == (True, "")


# ================================================================ T02
def test_t02_low_margin_with_second_marks_clarification(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", True,
                        raising=False)
    f = _mk_frame(_cls(low_margin=True, second_intent="天气查询"))
    assert f["needs_clarification"] is True
    _q = f.get("clarification_question") or ""
    assert "时间查询" in _q and "天气查询" in _q
    assert _q == "我不太确定你的意思，你是想问「时间查询」还是「天气查询」？"
    assert 0 < len(_q) <= 200
    assert SF.validate_semantic_frame(f) == (True, "")
    # v2.1 帧路径同样携带
    f21 = _mk_frame(_cls(low_margin=True, second_intent="天气查询"), schema="v21")
    assert f21["schema_version"] == SF.SCHEMA_VERSION_V21
    assert f21["needs_clarification"] is True
    assert f21.get("clarification_question") == _q
    assert SF.validate_semantic_frame(f21) == (True, "")


# ================================================================ T03
def test_t03_low_margin_without_second_and_same_second(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", True,
                        raising=False)
    f = _mk_frame(_cls(low_margin=True, second_intent=""))
    assert f["needs_clarification"] is True
    _q = f.get("clarification_question") or ""
    assert _q == "我不太确定你的意思，你是想「时间查询」吗？"
    assert "时间查询" in _q and len(_q) <= 200
    assert SF.validate_semantic_frame(f) == (True, "")
    # second 与 top 相同 → 走无 second 模板（不重复问同一意图）
    f2 = _mk_frame(_cls(low_margin=True, second_intent="时间查询"))
    assert f2["needs_clarification"] is True
    assert f2.get("clarification_question") == _q


# ================================================================ T04
def test_t04_fuse_second_intent_and_low_margin_preserved():
    r_low = IC.fuse({"keyword": {"知识查询": 0.50},
                     "semantic": {"深度分析": 0.49}})
    assert r_low["low_margin"] is True
    assert r_low["second_intent"] in ("知识查询", "深度分析")
    assert r_low["second_intent"] and r_low["second_intent"] != r_low["top_intent"]
    r_high = IC.fuse({"keyword": {"知识查询": 0.80},
                      "semantic": {"深度分析": 0.20}})
    assert r_high["low_margin"] is False
    assert r_high["second_intent"] == "深度分析"
    assert r_high["second_intent"] != r_high["top_intent"]
    r_one = IC.fuse({"keyword": {"知识查询": 0.30}})
    assert r_one["low_margin"] is False
    assert isinstance(r_one["second_intent"], str)
    # QICA→anchor.fusion 直透传两字段（源锚点核对）
    _qsrc = open(os.path.join(_ROOT, "nucleus", "qica", "QICA.py"),
                 encoding="utf-8").read()
    assert '"low_margin": bool(_fusion.get("low_margin"' in _qsrc
    assert '"second_intent": str(_fusion.get("second_intent"' in _qsrc


# ================================================================ T05
def test_t05_local_classify_passthrough_and_chain_to_frame(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_FRAME_SINGLE_SOURCE", True,
                        raising=False)
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", True,
                        raising=False)
    # _local_classify：从 fusion 透传 low_margin/second_intent（无顶层时）
    class _Q:
        def classify_internal(self, payload):
            return {"task_type": "时间查询", "suggested_method": "knowledge_retrieve",
                    "knowledge_paths": ["/知识"], "channel": "fast",
                    "fusion": {"low_margin": True, "second_intent": "天气查询"}}

    _ps = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    _ps._log = lambda *a, **k: None
    _ps.qica = _Q()
    _lr = _ps._local_classify("明天会下雨吗", "小林", "cid-446-lc")
    assert _lr["intent_type"] == "时间查询"
    assert _lr["low_margin"] is True
    assert _lr["second_intent"] == "天气查询"

    class _Q2:
        def classify_internal(self, payload):
            return {"task_type": "时间查询", "suggested_method": "knowledge_retrieve",
                    "knowledge_paths": ["/知识"], "channel": "fast"}

    _ps2 = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    _ps2._log = lambda *a, **k: None
    _ps2.qica = _Q2()
    _lr2 = _ps2._local_classify("明天会下雨吗", "小林", "cid-446-lc2")
    assert _lr2["low_margin"] is False and _lr2["second_intent"] == ""
    # 链路：local_result → _on_semantic_classify → _m49432_build_frame_single_source
    _s = _mk_psm({"intent_type": "时间查询", "suggested_method": "knowledge_retrieve",
                  "knowledge_paths": ["/知识"], "channel": "fast",
                  "low_margin": True, "second_intent": "天气查询"})
    _r, _p = _classify(_s, "cid-446-chain")
    assert _r["status"] == "classified"
    _sf = _p.get("semantic_frame")
    assert isinstance(_sf, dict)
    assert _sf["needs_clarification"] is True
    assert "时间查询" in _sf["clarification_question"]
    assert "天气查询" in _sf["clarification_question"]
    assert len(_sf["clarification_question"]) <= 200
    assert SF.validate_semantic_frame(_sf) == (True, "")
    # 开关关：同一链路帧 needs_clarification 仍 False（零变化）
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", False,
                        raising=False)
    _s2 = _mk_psm({"intent_type": "时间查询", "suggested_method": "knowledge_retrieve",
                   "knowledge_paths": ["/知识"], "channel": "fast",
                   "low_margin": True, "second_intent": "天气查询"})
    _r2, _p2 = _classify(_s2, "cid-446-chain-off")
    _sf2 = _p2.get("semantic_frame")
    assert _sf2["needs_clarification"] is False
    assert "clarification_question" not in _sf2


# ================================================================ T06
def test_t06_dispatcher_needs_clarify_closed_loop(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49446_LOW_MARGIN_CLARIFY", True,
                        raising=False)
    _f = _mk_frame(_cls(low_margin=True, second_intent="天气查询"), schema="v21")
    assert _f["needs_clarification"] is True
    _res = AD.dispatch(_f, CP.build_shadow_plan(_f), "cid-446-disp")
    assert _res["status"] == "needs_clarify"
    assert _res["gap"] == "clarify_required"
    assert _res["evidence"] == []
    assert AD.validate_action_result(_res) == (True, "")
    assert _res["frame_id"] == _f["frame_id"]
