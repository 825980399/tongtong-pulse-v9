# -*- coding: utf-8 -*-
"""493.449 A164 G2-WP1：execution_confidence 填值 + partial 状态一致性修复 单测。"""
from __future__ import annotations

import copy
import os
import sys
from collections import Counter

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import capability_plan as CP
from nucleus import intent_capability_table as ICT
from nucleus import semantic_frame_v2 as SF
from organs.brain import PulseSemanticComprehension as PSM


def _build(intent="知识查询", conf=0.8, content="测试问题", cid="cid-449",
           now=1790000000.0, method="knowledge_retrieve", paths=("/知识",)):
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    return s._m49432_build_frame_single_source(
        content, cid, intent, method, list(paths), conf, now=now)


def _assert_legal(frame):
    assert isinstance(frame, dict)
    assert frame["schema_version"] == SF.SCHEMA_VERSION_V21 == "semantic_frame_v2_1"
    assert SF.validate_semantic_frame(frame) == (True, "")
    confs = frame["confidences"]
    assert set(confs.keys()) == {
        "intent_confidence", "evidence_confidence", "execution_confidence"}
    for v in confs.values():
        assert isinstance(v, float) and 0.0 <= v <= 1.0
    assert confs["evidence_confidence"] == 0.0
    assert len(frame["uncertainties"]) == len(set(frame["uncertainties"]))
    assert set(frame["uncertainties"]) <= set(SF.UNCERTAINTY_ENUMS)


def _strip_two_fields(frame):
    c = copy.deepcopy(frame)
    c["confidences"].pop("execution_confidence")
    c.pop("uncertainties")
    return c


# ================================================================ T01
def test_t01_switch_default_false_and_off_old_behavior_26_rows(monkeypatch):
    assert config.ENABLE_M49448_EXECUTION_FILL is False
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", False, raising=False)
    rows = ICT.INTENT_CAPABILITY_TABLE
    assert len(rows) == 26
    assert Counter(r["status"] for r in rows.values()) == {
        "available": 13, "partial": 11, "unsupported": 2}
    for intent in rows:
        f, why = _build(intent, conf=0.8)
        assert why == "" and f is not None, (intent, why)
        _assert_legal(f)
        assert f["confidences"]["execution_confidence"] == 0.0
        # 开关关：旧逻辑 = 仅 _act=="none" or not _caps 才追加 executor_unavailable
        assert (intent == "子代理任务") == (
            "executor_unavailable" in f["uncertainties"]), intent
        # 已知旧口径缺口：partial 行「搜索获取」不标 executor_unavailable
        if intent == "搜索获取":
            assert "executor_unavailable" not in f["uncertainties"]
        if intent == "学习成长":
            # unsupported 但 caps/action 非空：旧逻辑也不标（本批只在开关开时修）
            assert "executor_unavailable" not in f["uncertainties"]


# ================================================================ T02
def test_t02_switch_on_26_rows_execution_matrix(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
    rows = ICT.INTENT_CAPABILITY_TABLE
    n_av = n_other = 0
    for intent, row in rows.items():
        f, why = _build(intent, conf=0.8)
        assert why == "" and f is not None, (intent, why)
        _assert_legal(f)
        _exec = f["confidences"]["execution_confidence"]
        _unc = f["uncertainties"]
        assert _exec in (0.0, 1.0)
        # 充要关系：execution_confidence == 0.0 ⇔ executor_unavailable in uncertainties
        assert (_exec == 0.0) == ("executor_unavailable" in _unc), (intent, _exec, _unc)
        if row["status"] == "available":
            n_av += 1
            assert _exec == 1.0 and "executor_unavailable" not in _unc, intent
        else:
            n_other += 1
            assert _exec == 0.0 and "executor_unavailable" in _unc, intent
    assert n_av == 13 and n_other == 13
    # partial 11 行（含「搜索获取」）与 unsupported 2 行均 fail-closed
    for intent in ("规则查阅", "搜索获取", "系统命令", "学习成长", "子代理任务"):
        f, _ = _build(intent)
        assert f["confidences"]["execution_confidence"] == 0.0
        assert "executor_unavailable" in f["uncertainties"]


# ================================================================ T03
def test_t03_multi_step_never_auto_one(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
    # 真实子代理任务：action none + caps 空 → _cap 兜底 multi_step
    f, why = _build("子代理任务", conf=0.8)
    assert why == "" and f is not None
    _assert_legal(f)
    assert f["executor"]["capability_id"] == "multi_step"
    assert f["confidences"]["execution_confidence"] == 0.0
    assert "executor_unavailable" in f["uncertainties"]
    # 合成：status=available 但 caps 为空 → _cap=multi_step，不得自动给 1
    monkeypatch.setattr(ICT, "lookup", lambda _i: {
        "intent": "知识查询", "intent_status": "available", "status": "available",
        "primary_action": "local_knowledge_retrieve", "capability_ids": []})
    f2, why2 = _build("知识查询", conf=0.8)
    assert why2 == "" and f2 is not None
    _assert_legal(f2)
    assert f2["executor"]["capability_id"] == "multi_step"
    assert f2["executor"]["provider"] == "multi_step:plan"
    assert f2["confidences"]["execution_confidence"] == 0.0
    assert "executor_unavailable" in f2["uncertainties"]
    # 合成：status=available 且 caps 只有 multi_step → cap_ok=False
    monkeypatch.setattr(ICT, "lookup", lambda _i: {
        "status": "available", "primary_action": "multi_step",
        "capability_ids": ["multi_step"]})
    f3, why3 = _build("知识查询", conf=0.8)
    assert why3 == "" and f3 is not None
    _assert_legal(f3)
    assert f3["executor"]["capability_id"] == "multi_step"
    assert f3["confidences"]["execution_confidence"] == 0.0
    assert "executor_unavailable" in f3["uncertainties"]


# ================================================================ T04
def test_t04_provider_unavailable_empty_or_py(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
    for fake in ("", "PulseKnowledgeRetriever.py:117", "legacy.py:1"):
        monkeypatch.setattr(CP, "resolve_provider_alias", lambda _p, _v=fake: _v)
        f, why = _build("知识查询", conf=0.8)
        assert why == "" and f is not None, (fake, why)
        _assert_legal(f)
        assert f["confidences"]["execution_confidence"] == 0.0
        assert "executor_unavailable" in f["uncertainties"]
        # executor.provider 输出为合法兜底别名（不得把 .py: 写进帧导致校验失败）
        prov = f["executor"]["provider"]
        assert prov == "local_knowledge_retrieve:default"
        assert ".py:" not in prov
        assert f["executor"]["capability_id"] == "local_knowledge_retrieve"
    # 关闭开关时保持旧行为：provider 为 .py: 仍交给 validate 拒绝（truthful_gap）
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", False, raising=False)
    monkeypatch.setattr(CP, "resolve_provider_alias",
                        lambda _p: "PulseKnowledgeRetriever.py:117")
    foff, whyoff = _build("知识查询", conf=0.8)
    assert foff is None and whyoff == "executor:provider"


# ================================================================ T05
def test_t05_only_two_fields_differ_and_schema_contract(monkeypatch):
    for intent, on_exec in (("知识查询", 1.0), ("搜索获取", 0.0),
                            ("状态查询", 1.0), ("时间日程", 1.0)):
        monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", False, raising=False)
        off, why_off = _build(intent, conf=0.8)
        assert why_off == "" and off is not None
        _assert_legal(off)
        monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
        on, why_on = _build(intent, conf=0.8)
        assert why_on == "" and on is not None
        _assert_legal(on)
        assert off["confidences"]["execution_confidence"] == 0.0
        assert on["confidences"]["execution_confidence"] == on_exec
        assert off["schema_version"] == on["schema_version"] == "semantic_frame_v2_1"
        # 除 execution_confidence 与 uncertainties 外逐字段相同
        assert _strip_two_fields(off) == _strip_two_fields(on), intent
        assert off["frame_id"] == on["frame_id"]
        assert off["goal_action"] == on["goal_action"]
        assert off["intent"] == on["intent"]
        assert off["executor"]["capability_id"] == on["executor"]["capability_id"]
        assert off["confidences"]["evidence_confidence"] == 0.0
        assert on["confidences"]["evidence_confidence"] == 0.0
        assert set(off["confidences"]) == set(on["confidences"]) == {
            "intent_confidence", "evidence_confidence", "execution_confidence"}


# ================================================================ T06
def test_t06_partial_fix_and_other_uncertainties_preserved(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
    # 搜索获取 partial：开=0.0 + executor_unavailable（修复旧缺口）
    f, why = _build("搜索获取", conf=0.8)
    assert why == "" and f is not None
    _assert_legal(f)
    assert f["confidences"]["execution_confidence"] == 0.0
    assert f["uncertainties"] == ["executor_unavailable"]
    # 低置信 + ambiguous_intent 既有判定不动，三者按序去重且枚举合法
    f2, why2 = _build("未登记意图", conf=0.3)
    assert why2 == "" and f2 is not None
    _assert_legal(f2)
    assert f2["confidences"]["execution_confidence"] == 0.0
    assert f2["uncertainties"] == [
        "low_intent_conf", "executor_unavailable", "ambiguous_intent"]
    # 开关关：低置信 + ambiguous 保留，partial 不额外加 executor_unavailable
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", False, raising=False)
    foff, _ = _build("搜索获取", conf=0.3)
    _assert_legal(foff)
    assert foff["uncertainties"] == ["low_intent_conf"]
    # available 行低置信开/关：low_intent_conf 保留且无 executor_unavailable
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
    fa, _ = _build("知识查询", conf=0.3)
    _assert_legal(fa)
    assert fa["confidences"]["execution_confidence"] == 1.0
    assert fa["uncertainties"] == ["low_intent_conf"]
