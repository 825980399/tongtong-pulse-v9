# -*- coding: utf-8 -*-
"""★493.437 A164 WP-2：ActionDispatcher 只读动作分派（默认开关关；观察不改终答）。

覆盖：ActionResult 契约/输入一致/6 状态枚举；evidence 空不得 ok；4 只读 provider 命中/缺/异常三态；
external_search/tool_execute blocked 不执行不联网；实际 method≠建议 method 记 intent_method_mismatch；
开关关零字段零调用；开关开只读观察写 trace 字段不改答。
"""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import action_dispatcher as AD
from nucleus import capability_plan as CP
from nucleus import dialogue_process_trace as TR
from nucleus import semantic_frame_v2 as SF
from organs.brain.PulseInnerWorld import PulseInnerWorld


# ---------------------------------------------------------------- 公共构造
def _frame(goal_action="local_knowledge_retrieve", cap=None, *,
           intent="知识查询", suggested_method="knowledge_retrieve",
           raw_text="成长记录", read_only=None, needs_clarification=False,
           cid="cid-437", now=1790000000.0):
    _cap = cap or goal_action
    _prov = CP.PROVIDERS.get(_cap, "multi_step:plan")
    _mode = ("search" if _cap == "external_search"
             else ("action" if _cap == "tool_execute" else "read"))
    _ro = (_cap not in ("external_search", "tool_execute")) if read_only is None else read_only
    _f = SF.build_semantic_frame(
        raw_text=raw_text, cid=cid,
        classification={"intent_type": intent, "suggested_method": suggested_method,
                        "knowledge_paths": ["/知识"], "confidence": 0.8,
                        "semantic_mapping_version": "v2_1_20261224"},
        now=now, schema_version=SF.SCHEMA_VERSION_V21, goal_action=goal_action,
        slots={k: "" for k in SF.SLOT_KEYS},
        intent={"qica_raw": intent, "mapped": "知识", "route_key_8": "知识",
                "source": "local"},
        executor={"capability_id": _cap, "provider": _prov, "mode": _mode,
                  "read_only": bool(_ro)},
        confidences={"intent_confidence": 0.8, "evidence_confidence": 0.0,
                     "execution_confidence": 0.6},
        uncertainties=[],
    )
    if needs_clarification:
        _f["needs_clarification"] = True
    return _f


def _plan(frame, cap=None, goal_id=None):
    """复用 build_shadow_plan 结构；确保计划含 executor.capability_id 的步骤。"""
    _cap = cap or frame["executor"]["capability_id"]
    _p = CP.build_shadow_plan(frame)
    if not isinstance(_p, dict):
        _p = {"schema_version": CP.SCHEMA_VERSION,
              "plan_id": "cp_" + frame["frame_id"],
              "frame_id": frame["frame_id"], "status": "shadow_ready", "steps": []}
    if not any(isinstance(s, dict) and s.get("capability_id") == _cap
               for s in _p["steps"]):
        _gid = goal_id or frame["goals"][0]["goal_id"]
        _step = {"step_id": "s0", "goal_id": _gid, "capability_id": _cap,
                 "provider": frame["executor"]["provider"], "params": {},
                 "preconditions": [], "read_only": True, "timeout_ms": 2000,
                 "expected_evidence": _cap,
                 "on_failure": "fallback_truthful_gap", "max_attempts": 1}
        _p = dict(_p)
        _p["steps"] = [_step] + list(_p["steps"])
    return _p


def _trace_rows(cid):
    _p = TR.out_path()
    if not os.path.isfile(_p):
        return []
    with open(_p, encoding="utf-8") as _f:
        _rows = []
        for _line in _f:
            if _line.strip():
                _r = json.loads(_line)
                if _r.get("correlation_id") == cid:
                    _rows.append(_r)
        return _rows


# ================================================================ T01
def test_t01_switches_and_contract_constants():
    assert config.ENABLE_M49432_ACTION_DISPATCH is False
    assert config.ENABLE_M49432_ACTION_DISPATCH_ENFORCE is False
    assert config.ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME is False
    assert AD.SCHEMA_VERSION == "action_result_v1"
    assert AD.STATUSES == ("ok", "blocked", "needs_clarify", "unsupported",
                           "error", "truthful_gap")
    assert AD.BLOCKED_CAPABILITIES == ("external_search", "tool_execute")
    assert AD.READONLY_CAPABILITIES == ("local_knowledge_retrieve",
                                        "dialogue_state_query", "self_awareness",
                                        "code_learning_stats")


# ================================================================ T02
def test_t02_action_result_contract_and_inputs_match():
    _f = _frame("local_knowledge_retrieve")
    _p = _plan(_f)
    _res = AD.dispatch(_f, _p, "cid-t02", providers={
        "local_knowledge_retrieve": lambda: [{"id": "k1", "summary": "知识命中"}]})
    assert set(_res.keys()) == set(AD.ACTION_RESULT_FIELDS)
    assert AD.validate_action_result(_res) == (True, "")
    assert _res["schema_version"] == "action_result_v1"
    assert _res["frame_id"] == _f["frame_id"]
    assert _res["plan_id"] == _p["plan_id"]
    assert _res["goal_id"] == _f["goals"][0]["goal_id"]
    assert _res["capability_id"] == "local_knowledge_retrieve"
    assert _res["provider"] == CP.PROVIDERS["local_knowledge_retrieve"]
    assert _res["status"] == "ok" and _res["evidence"]
    assert _res["evidence"][0]["id"] == "k1"
    assert _res["external_unverified"] is False
    assert isinstance(_res["elapsed_ms"], float) and _res["elapsed_ms"] >= 0
    # 契约校验必须拦截非法 status / 缺字段 / 额外字段 / evidence 空却 ok
    for _bad, _why in (
        (dict(_res, status="bogus"), "status"),
        ({k: v for k, v in _res.items() if k != "gap"}, "missing:gap"),
        (dict(_res, extra=1), "additionalProperties"),
        (dict(_res, schema_version="action_result_v0"), "schema_version"),
        (dict(_res, evidence=[], status="ok"), "ok_without_evidence"),
    ):
        assert AD.validate_action_result(_bad) == (False, _why)


# ================================================================ T03
@pytest.mark.parametrize("cap", AD.READONLY_CAPABILITIES)
def test_t03_readonly_four_caps_hit_missing_empty_error(cap):
    _f = _frame(cap, cap=cap)
    _p = _plan(_f)
    # 命中
    _hit = AD.dispatch(_f, _p, f"cid-hit-{cap}", providers={
        cap: lambda: [{"id": f"{cap}:hit", "summary": "命中"}]})
    assert _hit["status"] == "ok" and _hit["evidence"]
    assert AD.validate_action_result(_hit) == (True, "")
    # 缺 provider
    _miss = AD.dispatch(_f, _p, f"cid-miss-{cap}", providers={})
    assert _miss["status"] == "truthful_gap"
    assert _miss["gap"] == "provider_missing"
    assert _miss["evidence"] == []
    assert AD.validate_action_result(_miss) == (True, "")
    # 异常
    def _boom():
        raise ValueError("prov_bad")

    _err = AD.dispatch(_f, _p, f"cid-err-{cap}", providers={cap: _boom})
    assert _err["status"] == "truthful_gap"
    assert _err["gap"] == "provider_error:ValueError"
    assert _err["evidence"] == []
    # 空证据不得 ok
    _empty = AD.dispatch(_f, _p, f"cid-empty-{cap}", providers={cap: lambda: []})
    assert _empty["status"] == "truthful_gap"
    assert _empty["gap"] == "empty_evidence"
    assert _empty["status"] != "ok"
    # 归一器兜底：status=ok 且 evidence 空 → truthful_gap
    _norm = AD.normalize_action_result({"status": "ok", "evidence": []})
    assert _norm["status"] == "truthful_gap"
    assert _norm["gap"] == "empty_evidence"
    assert AD.validate_action_result(_norm) == (True, "")


# ================================================================ T04
def test_t04_external_search_and_tool_execute_blocked_no_execute():
    for _cap, _intent, _method in (
            ("external_search", "搜索获取", "knowledge_retrieve"),
            ("tool_execute", "系统命令", "rule_reason")):
        _f = _frame(_cap, cap=_cap, intent=_intent, suggested_method=_method,
                    read_only=False)
        _p = _plan(_f, cap=_cap)
        _calls = []

        def _poison(_c=_calls):
            _c.append("called")
            raise AssertionError("blocked capability must not call provider")

        _res = AD.dispatch(_f, _p, f"cid-block-{_cap}", providers={_cap: _poison})
        assert _calls == []
        assert _res["status"] == "blocked"
        assert _res["gap"] == f"blocked_readonly_only:{_cap}"
        assert _res["evidence"] == [] and _res["external_unverified"] is False
        assert _res["capability_id"] == _cap
        assert _res["provider"] == CP.PROVIDERS[_cap]
        assert AD.validate_action_result(_res) == (True, "")
    # execute_readonly_plan 仍阻断 external/tool，不得变成联网执行器
    _steps = []
    for _i, _cap in enumerate(("external_search", "tool_execute"), 1):
        _steps.append({"step_id": f"s{_i}", "goal_id": "g1", "capability_id": _cap,
                       "read_only": True, "on_failure": "skip_step"})
    _plan2 = {"schema_version": CP.SCHEMA_VERSION, "plan_id": "cp_sf_437_block",
              "frame_id": "sf_437_block", "status": "shadow_ready", "steps": _steps}
    _cp_calls = []
    _r2 = CP.execute_readonly_plan(
        _plan2, providers={
            "external_search": lambda: _cp_calls.append("ext") or [{"id": "x"}],
            "tool_execute": lambda: _cp_calls.append("tool") or [{"id": "y"}],
        }, context={})
    assert _cp_calls == []
    assert [s["status"] for s in _r2["steps"]] == ["blocked_not_allowed",
                                                   "blocked_not_allowed"]
    assert [s["gap"] for s in _r2["steps"]] == ["read_only_required",
                                                "read_only_required"]
    assert _r2["external_unverified"] is False


# ================================================================ T05
def test_t05_unsupported_needs_clarify_and_missing_inputs():
    # 澄清
    _f_clar = _frame("clarify", cap="dialogue_state_query",
                     needs_clarification=True)
    _r_clar = AD.dispatch(_f_clar, _plan(_f_clar), "cid-clar", providers={})
    assert _r_clar["status"] == "needs_clarify"
    assert _r_clar["gap"] == "clarify_required"
    # goal_action=none / 无适配器 / 多步未适配
    for _f2, _gap in (
            (_frame("none", cap="multi_step"), "goal_action_none"),
            (_frame("legs_learn_log", cap="legs_learn_log"),
             "adapter_missing:legs_learn_log"),
            (_frame("multi_step", cap="multi_step"), "adapter_missing:multi_step")):
        _r2 = AD.dispatch(_f2, _plan(_f2), "cid-unsup", providers={})
        assert _r2["status"] == "unsupported" and _r2["gap"] == _gap
        assert AD.validate_action_result(_r2) == (True, "")
    # 缺帧 / 非法 goal_action / 缺 executor / 缺 plan
    assert AD.dispatch(None, None)["gap"] == "frame_missing"
    _bad_act = _frame("local_knowledge_retrieve")
    _bad_act["goal_action"] = "bogus_action"
    assert AD.dispatch(_bad_act, _plan(_frame()), providers={})["gap"] == "invalid_goal_action"
    _bad_exec = _frame("local_knowledge_retrieve")
    _bad_exec["executor"] = None
    assert AD.dispatch(_bad_exec, None, providers={})["gap"] == "executor_missing"
    _ok_f = _frame("local_knowledge_retrieve")
    _r_plan = AD.dispatch(_ok_f, None, "cid-noplan", providers={})
    assert _r_plan["status"] == "unsupported" and _r_plan["gap"] == "plan_missing"
    assert AD.validate_action_result(_r_plan) == (True, "")


# ================================================================ T06
def test_t06_actual_method_mismatch_recorded_not_silent(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    assert AD.intent_method_mismatch("knowledge_retrieve", "direct_answer") is True
    assert AD.intent_method_mismatch("knowledge_retrieve", "knowledge_retrieve") is False
    assert AD.intent_method_mismatch("", "direct_answer") is False
    _f = _frame("local_knowledge_retrieve")
    _p = _plan(_f)
    _res = AD.dispatch(_f, _p, "cid-t06", providers={
        "local_knowledge_retrieve": lambda: [{"id": "k1", "summary": "知识命中"}]})
    _fields = AD.reconcile_trace_fields(
        _f, _res, suggested_method="knowledge_retrieve", actual_method="direct_answer")
    assert _fields["frame_id"] == _f["frame_id"]
    assert _fields["plan_id"] == _p["plan_id"]
    assert _fields["action_status"] == "ok"
    assert _fields["provider"] == CP.PROVIDERS["local_knowledge_retrieve"]
    assert _fields["evidence_ids"] == ["k1"]
    assert _fields["action_anomaly"] == "intent_method_mismatch"
    assert "handled_by" not in _fields and "would_handler" not in _fields
    # trace 落盘：建议 method vs 实际 method 不一致记 intent_method_mismatch
    cid = "cid-437-mm"
    TR._pending.clear()
    TR.begin(cid, "问题", "小林")
    TR.stamp(cid, suggested_method="knowledge_retrieve", **{
        k: v for k, v in _fields.items() if k != "action_anomaly"})
    TR.finish(cid, method="direct_answer", answer_preview="答")
    _row = _trace_rows(cid)[-1]
    assert _row.get("intent_method_mismatch") is True, _row
    assert _row.get("action_anomaly") == "intent_method_mismatch"
    assert _row.get("evidence_ids") == ["k1"]
    assert _row.get("plan_id") == _p["plan_id"]
    assert _row.get("provider") == CP.PROVIDERS["local_knowledge_retrieve"]
    assert _row.get("action_status") == "ok"
    # 建议与实际一致：不出现 intent_method_mismatch 字段（不误报）
    cid2 = "cid-437-mm-ok"
    TR.begin(cid2, "问题", "小林")
    TR.stamp(cid2, suggested_method="knowledge_retrieve",
             action_status="ok", evidence_ids=["k1"])
    TR.finish(cid2, method="knowledge_retrieve", answer_preview="答")
    _row2 = _trace_rows(cid2)[-1]
    assert "intent_method_mismatch" not in _row2
    assert "action_anomaly" not in _row2


# ================================================================ T07
def test_t07_switch_off_zero_fields_zero_dispatch(monkeypatch):
    assert config.ENABLE_M49432_ACTION_DISPATCH is False
    # trace sanitize：无 action_status 时零新增 key（即使 rec 带同名字段）
    _row = TR._sanitize({
        "correlation_id": "cid-437-off", "plan_id": "cp_x", "provider": "p:q",
        "evidence_ids": ["a"], "action_status": None,
        "intent_method_mismatch": True, "action_anomaly": "intent_method_mismatch"})
    for _k in ("plan_id", "action_status", "provider", "evidence_ids",
               "intent_method_mismatch", "action_anomaly"):
        assert _k not in _row, (_k, _row)
    # InnerWorld 观察入口开关关：不调用 dispatcher/build_shadow_plan、不写 trace 字段
    monkeypatch.setattr(AD, "dispatch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("dispatch_must_not_run")))
    monkeypatch.setattr(CP, "build_shadow_plan",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("plan_must_not_run")))
    _iw = PulseInnerWorld.__new__(PulseInnerWorld)
    _logs = []
    _iw._log = lambda lvl, msg, *a, **k: _logs.append(str(msg))
    _cid = "cid-437-off-iw"
    _ctx = SimpleNamespace(correlation_id=_cid, question="q", payload={})
    TR._pending.clear()
    TR.begin(_cid, "q", "小林")
    assert hasattr(PulseInnerWorld, "_m49437_action_observe")
    _iw._m49437_action_observe(_ctx, {"correlation_id": _cid,
                                      "semantic_frame": _frame()})
    _fin = TR.finish(_cid, method="direct_answer", answer_preview="旧答")
    assert _fin is not None
    assert not any("[493.437]" in _x for _x in _logs)
    for _k in ("plan_id", "action_status", "provider", "evidence_ids",
               "action_anomaly"):
        assert _k not in _fin, (_k, _fin)


# ================================================================ T08
def test_t08_switch_on_observe_writes_trace_fields_without_touching_answer(
        tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_ACTION_DISPATCH", True, raising=False)
    _f = _frame("local_knowledge_retrieve", raw_text="最近成长学习记录", now=1790000001.0)
    assert SF.validate_semantic_frame(_f) == (True, "")
    _iw = PulseInnerWorld.__new__(PulseInnerWorld)
    _logs = []
    _iw._log = lambda lvl, msg, *a, **k: _logs.append(str(msg))
    _iw._knowledge_retrieve = lambda q: "成长记录：已学习 3 条知识"
    _iw._get_self_inspector = lambda: None
    _iw.node_pool = None
    _cid = "cid-437-on"
    TR._pending.clear()
    TR.begin(_cid, "最近成长学习记录", "小林")
    _ctx = SimpleNamespace(correlation_id=_cid, question="最近成长学习记录",
                           payload={"correlation_id": _cid})
    _ans_before = _ctx.question
    _iw._m49437_action_observe(_ctx, {"correlation_id": _cid, "semantic_frame": _f})
    _fin = TR.finish(_cid, method="knowledge_retrieve", answer_preview="答")
    assert _ctx.question == _ans_before  # 观察不改 ctx/终答
    assert any("[493.437][WP-2]" in _x and _f["frame_id"] in _x for _x in _logs), _logs
    _row = _trace_rows(_cid)[-1]
    assert _row.get("frame_id") == _f["frame_id"]
    assert _row.get("plan_id") == "cp_" + _f["frame_id"]
    assert _row.get("action_status") == "ok"
    assert _row.get("provider") == CP.PROVIDERS["local_knowledge_retrieve"]
    assert isinstance(_row.get("evidence_ids"), list) and _row["evidence_ids"]
    assert _row["evidence_ids"][0].startswith("knowledge:")
    assert "intent_method_mismatch" not in _row
    # 开关开但缺帧：记 truthful_gap + frame_missing（不崩、不改答）
    _cid2 = "cid-437-on-missing"
    TR.begin(_cid2, "q", "小林")
    _iw._m49437_action_observe(
        SimpleNamespace(correlation_id=_cid2, question="q", payload={}),
        {"correlation_id": _cid2})
    _fin2 = TR.finish(_cid2, method="knowledge_retrieve", answer_preview="答")
    assert _fin2.get("action_status") == "truthful_gap"
    assert _fin2.get("evidence_ids") == []
    assert _fin2.get("action_anomaly") == "frame_missing"
    assert any("frame_missing" in _x and _cid2[:24] in _x for _x in _logs), _logs


# ================================================================ T09
def test_t09_default_readonly_providers_adapters_from_context():
    class _Pool:
        def query(self, evol_level=None, space_path_prefix=None, limit=20):
            return [{"node_id": "n1", "space_path": "/自我理解/代码/x",
                     "value": "代码学习节点", "timestamp": 1790000000.0}]

    class _Insp:
        def detect_code_issues(self, target_organs=None, min_severity="medium"):
            return [{"severity": "high", "file": "a.py", "line": 3,
                     "description": "缺少处理分支", "type": "missing_handler"}]

    _ctx = {
        "question": "成长记录",
        "knowledge_retrieve": lambda q: "本地知识命中",
        "dialogue_state_view": {"last_turn": {"question": "上一问",
                                              "answer_preview": "上一答",
                                              "method": "direct_answer"}},
        "self_inspector": _Insp(),
        "node_pool": _Pool(),
    }
    _prov = AD.build_readonly_providers(_ctx)
    assert set(AD.READONLY_CAPABILITIES) == set(_prov)
    for _cap in AD.READONLY_CAPABILITIES:
        _f = _frame(_cap, cap=_cap)
        _res = AD.dispatch(_f, _plan(_f), f"cid-ad-{_cap}", providers=_prov)
        assert _res["status"] == "ok", (_cap, _res)
        assert _res["evidence"] and AD.validate_action_result(_res) == (True, "")
    # 空 context：只读适配器全缺 → truthful_gap/provider_missing
    assert AD.build_readonly_providers({}) == {}
    _f0 = _frame("self_awareness", cap="self_awareness")
    _r0 = AD.dispatch(_f0, _plan(_f0), "cid-ad-none", context={})
    assert _r0["status"] == "truthful_gap" and _r0["gap"] == "provider_missing"
