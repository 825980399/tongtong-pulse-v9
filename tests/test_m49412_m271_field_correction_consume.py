# -*- coding: utf-8 -*-
"""493.412 WP-C4：M271 字段级校正请求消费通道 + external_unverified 只升不降 + 观察项清理。"""
from __future__ import annotations

import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config
from nucleus import dialogue_process_trace as TR
from nucleus.const import InferenceEvent
from organs.brain import PulseAllAssistanceContract as C
from organs.brain.PulseInnerWorld import PulseInnerWorld as IW

TARGET = "PulseInnerWorld._fallback_to_lung_model"


@pytest.fixture(autouse=True)
def _clean_trace():
    TR._pending.clear()
    yield
    TR._pending.clear()


def _mk_iw(provider=None):
    iw = IW.__new__(IW)
    iw.node_pool = None
    iw.logs = []
    iw.emits = []
    iw.gap_calls = []
    iw._log = lambda lvl, msg="", *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **kw: iw.emits.append((et, dict(payload or {}), kw))
    iw._enhance_answer = lambda **k: k.get("answer", "")
    iw._m269_record_gap = lambda q, reason: iw.gap_calls.append((q, reason)) or "gap-id"
    iw._m271_build_delegate_brief = lambda *a, **k: (
        (_ for _ in ()).throw(AssertionError("legacy delegate brief 不得被调用")))
    if provider is not None:
        iw._m271_field_correction_provider = provider
    return iw


def _ctx(cid="cid:412", question="技术架构是什么", user="小林"):
    return SimpleNamespace(
        question=question, correlation_id=cid, user_name=user,
        payload={"strategy_context": {}}, _question_complexity=0.3,
        empathetic_note="", _memory_context={})


LOCAL_GUIDANCE = {"answer": "技术架构是系统各部分的组合方式与边界划分"}
SUFFIX = "\n（外部未核验校正建议：可补充外部证据核对）"


def _run(iw, ctx, guidance=None):
    out = iw._fallback_to_lung_model(ctx, guidance=guidance or LOCAL_GUIDANCE)
    res = [(et, p) for et, p, _ in iw.emits if et == InferenceEvent.RESULT]
    assert len(res) == 1
    return out, res[0][1]


def test_01_contract_builder_arbiter_from_real_request():
    assert config.ENABLE_M271_FIELD_CORRECTION_CONSUME is True
    assert config.ENABLE_M271_LOCAL_FIRST is True
    iw = _mk_iw()
    ctx = _ctx()
    und = iw._m271_build_local_understanding(ctx, guidance={})
    req = iw._m271_build_field_correction_request(und)
    assert req["local_uncertainty"] == und["uncertainty"] == "本地没有足够证据理解这个问题"
    assert req["whole_question_delegate"] is False
    assert req["fields_for_correction"] == ["evidence_refs", "uncertainty"]
    prop = C.build_evidence_suggestion_proposal(
        correlation_id="cid:412:t1", request=req,
        correction={
            "evidence_refs": [{"node_id": "n1", "path": "local_notes",
                               "summary": "外部证据建议"}],
            "uncertainty": "需补充外部证据核对",
            "confidence": 0.5, "provider": "fake_provider",
            "model": "fake_model", "prompt_hash": "ph",
            "lesson_id": "lesson-1",
        }, now=100.0)
    assert prop is not None
    assert set(prop.keys()) == set(C._FIXED_FIELDS) and len(prop) == 16
    assert prop["schema_version"] == C.SCHEMA_VERSION
    assert prop["stage"] == "evidence_suggestion" and prop["target"] == TARGET
    assert prop["external_unverified"] is True and prop["applied"] is False
    assert prop["correlation_id"] == "cid:412:t1" and prop["ts"] == 100.0
    assert prop["local_value_before"] == {
        "evidence_refs": [], "uncertainty": req["local_uncertainty"]}
    assert prop["proposal"]["evidence_refs_add"] == [
        {"node_id": "n1", "path": "local_notes", "summary": "外部证据建议"}]
    assert prop["proposal"]["uncertainty_suggest"] == "需补充外部证据核对"
    assert prop["provider"] == "fake_provider"
    assert prop["model"] == "fake_model"
    assert prop["lesson_id"] == "lesson-1"
    assert C.arbitrate_evidence_suggestion_proposal(prop, request=req) == (True, "")
    # whole_question_delegate 非 False → builder None
    bad_req = dict(req, whole_question_delegate=True)
    assert C.build_evidence_suggestion_proposal(
        correlation_id="c", request=bad_req, correction={"uncertainty": "x"}) is None
    # 非 dict request/correction → None
    assert C.build_evidence_suggestion_proposal(
        correlation_id="c", request=None, correction={}) is None
    assert C.build_evidence_suggestion_proposal(
        correlation_id="c", request=req, correction="bad") is None


def test_02_local_first_applied_end_to_end():
    seen_requests = []

    def _provider(req):
        seen_requests.append(req)
        # provider 只见副本，尝试污染不得影响内部请求/结果
        req["target"] = "HACKED"
        req["evidence_refs"].append({"node_id": "evil"})
        return {
            "evidence_refs": [{"node_id": "n1", "path": "local_notes",
                               "summary": "外部证据建议"}],
            "uncertainty": "可补充外部证据核对",
            "provider": "fake_provider",
            "model": "fake_model",
            "lesson_id": "lesson-1",
        }

    iw = _mk_iw(provider=_provider)
    ctx = _ctx(cid="cid:412:applied")
    out, payload = _run(iw, ctx)
    assert out["status"] == "m271_local_evidence"
    local_ans = "根据我现有的本地知识：技术架构是系统各部分的组合方式与边界划分"
    assert out["answer"] == local_ans + SUFFIX
    res = out["field_correction_result"]
    assert res["schema_version"] == "m493412_m271_corr_v1"
    assert res["applied"] is True and res["reject_reason"] == ""
    assert res["fields_applied"] == ["evidence_refs", "uncertainty"]
    assert res["external_unverified"] is True
    assert res["corrected_evidence_refs"] == [
        {"node_id": "n1", "path": "local_notes", "summary": "外部证据建议"}]
    assert res["corrected_uncertainty"] == "可补充外部证据核对"
    assert res["provider"] == "fake_provider" and res["model"] == "fake_model"
    assert res["lesson_id"] == "lesson-1"
    assert out["final_answer_source"] == "external_correction"
    assert out["external_unverified"] is True
    assert out["applied_proposals"] == [f"evidence_suggestion:{TARGET}"]
    assert out["final_answer_evidence_list"][0] == (
        "external_unverified|local_notes|n1|外部证据建议")
    assert out["field_correction_request"]["local_uncertainty"] == ""
    assert payload["answer"] == out["answer"]
    assert payload["field_correction_result"] == res
    assert payload["final_answer_source"] == "external_correction"
    assert payload["external_unverified"] is True
    assert payload["applied_proposals"] == [f"evidence_suggestion:{TARGET}"]
    assert payload["final_answer_evidence_list"] == out["final_answer_evidence_list"]
    assert iw._last_m271_field_result == res
    assert iw._last_m271_field_request["target"] == TARGET
    assert len(iw._last_m271_field_request["evidence_refs"]) == 1
    assert all((not isinstance(x, dict)) or x.get("node_id") != "evil"
               for x in iw._last_m271_field_request["evidence_refs"])
    assert seen_requests and seen_requests[0] is not iw._last_m271_field_request
    assert not any(p.get("method") == "inference_fallback_to_lung" for _, p, _ in iw.emits)
    assert "delegate_prompt" not in payload and "delegate_brief" not in payload
    assert iw.gap_calls == []
    assert any("[493.412][M271字段校正]" in m and "applied=True" in m for m in iw.logs)


def _run_rejection(iw_factory, expected, _ctx_factory=_ctx):
    iw = iw_factory()
    ctx = _ctx_factory()
    out, payload = _run(iw, ctx)
    res = out["field_correction_result"]
    assert res["applied"] is False, (expected, res)
    assert res["reject_reason"] == expected, (expected, res)
    assert res["external_unverified"] is False
    assert out["final_answer_source"] == "local"
    assert out["external_unverified"] is False
    assert out["applied_proposals"] == []
    assert out["final_answer_evidence_list"] == []
    assert out["answer"] == ("根据我现有的本地知识："
                             "技术架构是系统各部分的组合方式与边界划分")
    assert payload["final_answer_source"] == "local"
    assert payload["external_unverified"] is False
    assert payload["applied_proposals"] == []
    assert iw._last_m271_field_result == res
    return iw, out, payload


def test_03_rejection_matrix_all_paths():
    # no_provider
    iw0, out0, _ = _run_rejection(lambda: _mk_iw(), "no_provider")
    assert any("reason=no_provider" in m for m in iw0.logs)
    assert out0["field_correction_request"]["local_understanding"]

    def _raise(_req):
        raise RuntimeError("provider boom")

    _run_rejection(lambda: _mk_iw(provider=_raise), "provider_error")
    _run_rejection(lambda: _mk_iw(provider=lambda req: "not-dict"), "provider_error")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"whole_question_delegate": True}),
                   "would_override_final_answer")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"answer": "篡改整题"}),
                   "would_override_final_answer")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"final_answer": "篡改"}),
                   "would_override_final_answer")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"memory_write": True}),
                   "would_write_memory_or_ontology")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"ontology_write": True}),
                   "would_write_memory_or_ontology")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"unknown_key": 1}),
                   "op_not_allowed_for_stage")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"query_plan_suggest": {}}),
                   "op_not_allowed_for_stage")
    _run_rejection(
        lambda: _mk_iw(provider=lambda req: {"evidence_refs": [
            {"node_id": f"n{i}", "path": "p", "summary": "s"} for i in range(4)]}),
        "evidence_refs_invalid")
    _run_rejection(
        lambda: _mk_iw(provider=lambda req: {"evidence_refs": [
            {"node_id": "", "path": "", "summary": "   "}]}),
        "evidence_refs_invalid")
    _run_rejection(
        lambda: _mk_iw(provider=lambda req: {"evidence_refs": "not-a-list"}),
        "evidence_refs_invalid")
    _run_rejection(
        lambda: _mk_iw(provider=lambda req: {"uncertainty": "   "}),
        "uncertainty_invalid")
    _run_rejection(
        lambda: _mk_iw(provider=lambda req: {"uncertainty": "x" * 201}),
        "uncertainty_invalid")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"confidence": 1.2}),
                   "confidence_out_of_range")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"confidence": True}),
                   "confidence_out_of_range")
    _run_rejection(lambda: _mk_iw(provider=lambda req: {"external_unverified": False}),
                   "external_source_unverified")


def test_04_switch_false_rollback(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M271_FIELD_CORRECTION_CONSUME", False, raising=False)
    calls = []

    def _provider(req):
        calls.append(req)
        return {"uncertainty": "should not consume"}

    iw = _mk_iw(provider=_provider)
    ctx = _ctx(cid="cid:412:rollback")
    out, payload = _run(iw, ctx)
    assert calls == []
    assert out == {"status": "m271_local_evidence",
                   "answer": "根据我现有的本地知识：技术架构是系统各部分的组合方式与边界划分"}
    assert "field_correction_request" in payload
    for _k in ("field_correction_result", "final_answer_source",
               "applied_proposals", "external_unverified",
               "final_answer_evidence_list"):
        assert _k not in payload, _k
        assert _k not in out, _k
    assert not hasattr(iw, "_last_m271_field_result")


def test_05_background_no_provider_call():
    calls = []

    def _provider(req):
        calls.append(req)
        return {"uncertainty": "不应调用"}

    iw = _mk_iw(provider=_provider)
    ctx = _ctx(cid="cid:412:bg")
    out = iw._fallback_to_lung_model(
        ctx, guidance=LOCAL_GUIDANCE, is_background=True)
    assert out == {"status": "m271_local_background_skipped", "answer": None}
    assert calls == []
    assert iw.emits == []
    # 直接 helper 的 background 分支也不调 provider
    req = {"target": TARGET, "whole_question_delegate": False,
           "evidence_refs": [], "fields_for_correction": ["evidence_refs", "uncertainty"]}
    res = iw._m271_consume_field_correction(req, {}, is_background=True)
    assert res["reject_reason"] == "background_skipped" and res["applied"] is False
    assert calls == []


def test_06_real_trace_integration_applied_and_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    TR._pending.clear()

    iw_a = _mk_iw(provider=lambda req: {
        "evidence_refs": [{"node_id": "n1", "path": "local_notes",
                           "summary": "外部证据建议"}],
        "uncertainty": "可补充外部证据核对"})
    cid_a = "cid:412:trace:applied"
    TR.begin(cid_a, "技术架构是什么", "小林")
    out_a, _ = _run(iw_a, _ctx(cid=cid_a))
    row_a = TR.finish(cid_a, method=out_a["status"], answer_preview=out_a["answer"])
    assert row_a["final_answer_source"] == "external_correction"
    assert row_a["external_unverified"] is True
    assert row_a["applied_proposals"] == [f"evidence_suggestion:{TARGET}"]
    assert any(str(x).startswith("external_unverified|")
               for x in (row_a.get("final_answer_evidence_list") or []))

    iw_r = _mk_iw(provider=lambda req: {"uncertainty": "   "})
    cid_r = "cid:412:trace:rejected"
    TR.begin(cid_r, "技术架构是什么", "小林")
    out_r, _ = _run(iw_r, _ctx(cid=cid_r))
    row_r = TR.finish(cid_r, method=out_r["status"], answer_preview=out_r["answer"])
    assert row_r["final_answer_source"] == "local"
    assert row_r["external_unverified"] is False
    assert row_r["applied_proposals"] == []
    TR._pending.clear()


def test_07_trace_external_unverified_monotonic(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49411_TRACE_FINAL_FIELDS", True, raising=False)
    TR._pending.clear()
    # stamp True 后 False 不降级
    TR.begin("cid:412:mono:stamp", "q", "小林")
    TR.stamp("cid:412:mono:stamp", external_unverified=True)
    TR.stamp("cid:412:mono:stamp", external_unverified=False)
    row1 = TR.finish("cid:412:mono:stamp", method="m", answer_preview="a")
    assert row1["external_unverified"] is True
    # record external_unverified=False + llm_applied=True 经 _finish_one 升 True
    TR.begin("cid:412:mono:up", "q", "小林")
    TR.stamp("cid:412:mono:up", external_unverified=False, llm_applied=True)
    row2 = TR.finish("cid:412:mono:up", method="m", answer_preview="a")
    assert row2["external_unverified"] is True
    assert row2["final_answer_source"] == "external_correction"
    # 派生 False 不得把已有 True 降为 False
    TR.begin("cid:412:mono:keep", "q", "小林")
    TR.stamp("cid:412:mono:keep", external_unverified=True, llm_applied=False,
             final_answer_source="local")
    row3 = TR.finish("cid:412:mono:keep", method="m", answer_preview="a")
    assert row3["external_unverified"] is True
    assert row3["final_answer_source"] == "local"
    TR._pending.clear()
