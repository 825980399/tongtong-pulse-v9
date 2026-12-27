# -*- coding: utf-8 -*-
"""493.462 A164 G2-WP3：execution=0 影子门控 + 低证据 would_evidence_gap 影子 trace 单测。

覆盖：开关默认（decision=False / EVIDENCE_MIN=0.5 / WP1/WP2 仍 False / S3/S4 不动）；
开关关逐字旧行为；开关开 + execution_fill 门控（exec=0+executor_unavailable 不调 provider）；
G1 澄清优先；EXECUTION_FILL=False 无 executor_unavailable 不误杀；低/高证据 trace 影子标记；
trace 仅 True 输出、保留 action_anomaly、would_rewrite/honest_reason 语义不变；
控制样本：provider 求值次数与门控命中次数（应检 N / 实检 M）。
"""
from __future__ import annotations

import copy
import json
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import action_dispatcher as AD
from nucleus import capability_plan as CP
from nucleus import confidence_backfill as CB
from nucleus import dialogue_process_trace as TR
from nucleus import semantic_frame_v2 as SF
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _mk_frame(exec_conf=1.0, uncertainties=(), *, evidence_needs=None,
              intent_conf=0.8, goal_action="local_knowledge_retrieve",
              capability_id="local_knowledge_retrieve", cid="cid-462",
              now=1790000000.0, needs_clarification=False):
    f = SF.build_semantic_frame(
        raw_text="最近成长学习记录", cid=cid,
        classification={"intent_type": "知识查询",
                        "suggested_method": "knowledge_retrieve",
                        "knowledge_paths": ["/知识"], "confidence": intent_conf,
                        "semantic_mapping_version": "v2_1_20261224"},
        now=now, schema_version=SF.SCHEMA_VERSION_V21,
        goal_action=goal_action,
        slots={k: "" for k in SF.SLOT_KEYS},
        intent={"qica_raw": "知识查询", "mapped": "知识",
                "route_key_8": "知识", "source": "local"},
        executor={"capability_id": capability_id,
                  "provider": CP.PROVIDERS.get(capability_id, "multi_step:plan"),
                  "mode": "read", "read_only": True},
        confidences={"intent_confidence": intent_conf,
                     "evidence_confidence": 0.0,
                     "execution_confidence": float(exec_conf)},
        uncertainties=list(uncertainties),
    )
    if evidence_needs is not None:
        f["evidence_needs"] = copy.deepcopy(evidence_needs)
    if needs_clarification:
        f["needs_clarification"] = True
    assert SF.validate_semantic_frame(f) == (True, ""), SF.validate_semantic_frame(f)
    return f


def _plan(frame):
    p = CP.build_shadow_plan(frame)
    if not isinstance(p, dict):
        p = {"schema_version": CP.SCHEMA_VERSION,
             "plan_id": "cp_" + frame["frame_id"], "frame_id": frame["frame_id"],
             "status": "shadow_ready", "steps": []}
    cap = frame["executor"]["capability_id"]
    if not any(isinstance(s, dict) and s.get("capability_id") == cap
               for s in p["steps"]):
        p = dict(p)
        p["steps"] = [{
            "step_id": "s0", "goal_id": frame["goals"][0]["goal_id"],
            "capability_id": cap, "provider": frame["executor"]["provider"],
            "params": {}, "preconditions": [], "read_only": True,
            "timeout_ms": 2000, "expected_evidence": cap,
            "on_failure": "fallback_truthful_gap", "max_attempts": 1,
        }] + list(p["steps"])
    return p


def _trace_rows(cid):
    path = TR.out_path()
    if not os.path.isfile(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                row = json.loads(line)
                if row.get("correlation_id") == cid:
                    rows.append(row)
    return rows


def _mk_iw(retrieve=None):
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._knowledge_retrieve = retrieve or (
        lambda _q: [{"id": "k1", "source": "local_knowledge_retrieve",
                     "summary": "成长记录：已学习 3 条知识", "unverified": False}])
    iw._get_self_inspector = lambda: None
    iw.node_pool = None
    return iw


# ================================================================ T01
def test_t01_switches_defaults_and_s3_s4_untouched():
    assert config.ENABLE_M49448_CONFIDENCE_DECISION is False
    assert config.M49448_EVIDENCE_MIN == 0.5
    assert config.ENABLE_M49448_EXECUTION_FILL is False
    assert config.ENABLE_M49448_EVIDENCE_BACKFILL is False
    # S3/S4 两开关全程保持 False，不改终答
    assert config.ENABLE_M49433_HONEST_GATE is False
    assert config.M49433_HONEST_GATE_ENFORCE is False
    assert AD._m49462_confidence_decision_on() is False
    assert AD._m49462_execution_fill_on() is False


# ================================================================ T02
def test_t02_switch_off_old_dispatch_and_zero_new_trace_key(monkeypatch):
    # available/partial 帧：开关关即使 exec=0 + executor_unavailable 也走旧路调用 provider
    calls = []

    def _prov():
        calls.append("called")
        return [{"id": "k1", "summary": "知识命中"}]

    for _unc, _exec in (([], 1.0), (["executor_unavailable"], 0.0)):
        _f = _mk_frame(exec_conf=_exec, uncertainties=_unc, evidence_needs=[])
        _res = AD.dispatch(_f, _plan(_f), "cid-462-off", providers={
            "local_knowledge_retrieve": _prov})
        assert _res["status"] == "ok"
        assert AD.validate_action_result(_res) == (True, "")
    assert len(calls) == 2
    # trace sanitize：would_evidence_gap 仅 True 时登记，False/缺省零新增 key
    _row = TR._sanitize({"correlation_id": "cid-462-trace", "intent": "知识查询"})
    assert "would_evidence_gap" not in _row
    _row_false = TR._sanitize({"correlation_id": "cid-462-trace2",
                               "would_evidence_gap": False})
    assert "would_evidence_gap" not in _row_false
    _row_true = TR._sanitize({"correlation_id": "cid-462-trace3",
                              "would_evidence_gap": True})
    assert _row_true.get("would_evidence_gap") is True


# ================================================================ T03
def test_t03_decision_on_with_execution_fill_gates_exec_zero(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49448_CONFIDENCE_DECISION", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49448_EXECUTION_FILL", True, raising=False)
    calls = []

    def _prov():
        calls.append("called")
        return [{"id": "k1", "summary": "知识命中"}]

    # exec=0 + executor_unavailable → unsupported/executor_unavailable，provider 0 次
    _f0 = _mk_frame(exec_conf=0.0, uncertainties=["executor_unavailable"],
                    evidence_needs=[])
    _r0 = AD.dispatch(_f0, _plan(_f0), "cid-462-gate0", providers={
        "local_knowledge_retrieve": _prov})
    assert _r0["status"] == "unsupported"
    assert _r0["gap"] == "executor_unavailable"
    assert _r0["provider"] == CP.PROVIDERS["local_knowledge_retrieve"]
    assert _r0["evidence"] == []
    assert AD.validate_action_result(_r0) == (True, "")
    assert calls == []
    # exec=1 → provider 被调用且 ok
    _f1 = _mk_frame(exec_conf=1.0, uncertainties=[], evidence_needs=[])
    _r1 = AD.dispatch(_f1, _plan(_f1), "cid-462-gate1", providers={
        "local_knowledge_retrieve": _prov})
    assert _r1["status"] == "ok"
    assert calls == ["called"]
    assert AD.validate_action_result(_r1) == (True, "")


# ================================================================ T04
def test_t04_decision_and_fill_on_exec_zero_without_unc_gated():
    # EXECUTION_FILL=True 时，exec=0 本身即判不可执行（即使无 executor_unavailable）
    import config as _cfg
    _old_cd = _cfg.ENABLE_M49448_CONFIDENCE_DECISION
    _old_fill = _cfg.ENABLE_M49448_EXECUTION_FILL
    _cfg.ENABLE_M49448_CONFIDENCE_DECISION = True
    _cfg.ENABLE_M49448_EXECUTION_FILL = True
    try:
        calls = []
        _f = _mk_frame(exec_conf=0.0, uncertainties=[], evidence_needs=[])
        _r = AD.dispatch(_f, _plan(_f), "cid-462-fill", providers={
            "local_knowledge_retrieve": lambda: calls.append("x") or [{"id": "k"}]})
        assert _r["status"] == "unsupported"
        assert _r["gap"] == "executor_unavailable"
        assert calls == []
        # EXECUTION_FILL=False 且无 executor_unavailable：不得把 WP1 默认 0 误判成不可执行
        _cfg.ENABLE_M49448_EXECUTION_FILL = False
        _r2 = AD.dispatch(_f, _plan(_f), "cid-462-nofill", providers={
            "local_knowledge_retrieve": lambda: [{"id": "k", "summary": "命中"}]})
        assert _r2["status"] == "ok"
    finally:
        _cfg.ENABLE_M49448_CONFIDENCE_DECISION = _old_cd
        _cfg.ENABLE_M49448_EXECUTION_FILL = _old_fill


# ================================================================ T05
def test_t05_g1_clarify_priority_over_execution_gate():
    import config as _cfg
    _old_cd = _cfg.ENABLE_M49448_CONFIDENCE_DECISION
    _old_fill = _cfg.ENABLE_M49448_EXECUTION_FILL
    _cfg.ENABLE_M49448_CONFIDENCE_DECISION = True
    _cfg.ENABLE_M49448_EXECUTION_FILL = True
    try:
        calls = []
        _f = _mk_frame(exec_conf=0.0, uncertainties=["executor_unavailable"],
                       needs_clarification=True, evidence_needs=[])
        _r = AD.dispatch(_f, _plan(_f), "cid-462-clar", providers={
            "local_knowledge_retrieve": lambda: calls.append("x") or []})
        assert _r["status"] == "needs_clarify"
        assert _r["gap"] == "clarify_required"
        assert calls == []
        # goal_action=clarify 同样优先
        _f2 = _mk_frame(exec_conf=0.0, uncertainties=["executor_unavailable"],
                        goal_action="clarify", capability_id="dialogue_state_query",
                        evidence_needs=[])
        _r2 = AD.dispatch(_f2, _plan(_f2), "cid-462-clar2", providers={
            "dialogue_state_query": lambda: calls.append("y") or []})
        assert _r2["status"] == "needs_clarify"
        assert calls == []
        # goal_action=none 仍先于 execution 门控
        _f3 = _mk_frame(exec_conf=0.0, uncertainties=["executor_unavailable"],
                        goal_action="none", capability_id="multi_step",
                        evidence_needs=[])
        _r3 = AD.dispatch(_f3, _plan(_f3), "cid-462-none", providers={})
        assert _r3["gap"] == "goal_action_none"
    finally:
        _cfg.ENABLE_M49448_CONFIDENCE_DECISION = _old_cd
        _cfg.ENABLE_M49448_EXECUTION_FILL = _old_fill


# ================================================================ T06
def _run_observe_cycle(tmp_path, monkeypatch, cid, *, decision_on, retrieve,
                       with_anomaly=False, monkeypatch_reconcile=None):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49432_ACTION_DISPATCH", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49448_CONFIDENCE_DECISION", decision_on,
                        raising=False)
    monkeypatch.setattr(config, "ENABLE_M49448_EVIDENCE_BACKFILL", True, raising=False)
    _iw = _mk_iw(retrieve)
    _f = _mk_frame(exec_conf=0.0, uncertainties=[], evidence_needs=[],
                   cid=cid)
    payload = {"correlation_id": cid, "semantic_frame": _f}
    TR._pending.clear()
    TR.begin(cid, "最近成长学习记录", "小林")
    ctx = SimpleNamespace(correlation_id=cid, question="最近成长学习记录",
                          payload=payload)
    if monkeypatch_reconcile is not None:
        monkeypatch_reconcile()
    _out = _iw._m49437_action_observe(ctx, payload)
    assert isinstance(_out, dict) and _out.get("status") == "ok"
    assert ctx.question == "最近成长学习记录"
    fin = TR.finish(cid, method="knowledge_retrieve", answer_preview="答")
    row = _trace_rows(cid)[-1]
    assert fin is not None
    return _iw, payload, row, _out


def test_t06_low_evidence_shadow_trace_and_answer_unchanged(tmp_path, monkeypatch):
    # 低证据：1 条 unverified=True → evidence_confidence=0.0 < 0.5 → would_evidence_gap=True
    _low_retrieve = lambda _q: [{"id": "u1", "source": "local_knowledge_retrieve",
                                 "summary": "未验证证据", "unverified": True}]
    iw_on, payload_on, row_on, out_on = _run_observe_cycle(
        tmp_path / "on", monkeypatch, "cid-462-low-on", decision_on=True,
        retrieve=_low_retrieve)
    assert row_on.get("would_evidence_gap") is True
    assert row_on.get("action_status") == "ok"
    assert row_on.get("evidence_confidence") == 0.0
    assert row_on.get("evidence_count") == 1
    # 不改终答：ctx.question / payload semantic frame raw_text 不被改写
    assert payload_on["semantic_frame"]["raw_text"] == "最近成长学习记录"
    assert "would_rewrite" not in row_on and "honest_reason" not in row_on
    # 对照 decision 关：无 would_evidence_gap，其余对账字段一致、答案文本一致
    iw_off, _payload_off, row_off, out_off = _run_observe_cycle(
        tmp_path / "off", monkeypatch, "cid-462-low-off", decision_on=False,
        retrieve=_low_retrieve)
    assert "would_evidence_gap" not in row_off
    for _k in ("status", "gap", "provider", "evidence", "external_unverified",
               "capability_id"):
        assert out_on.get(_k) == out_off.get(_k), _k
    for _k in ("action_status", "evidence_ids", "answer_preview",
               "action_anomaly"):
        assert row_on.get(_k) == row_off.get(_k), _k
    assert row_on.get("frame_id") == payload_on["semantic_frame"]["frame_id"]
    assert row_on.get("plan_id") and row_off.get("plan_id")
    assert row_on.get("answer_preview") == "答"
    # 高证据：verified 证据 evidence_confidence=1.0 → 无 would_evidence_gap
    _high_retrieve = lambda _q: [{"id": "v1", "source": "local_knowledge_retrieve",
                                  "summary": "已验证证据", "unverified": False}]
    _iw_h, _payload_h, row_high, _out_high = _run_observe_cycle(
        tmp_path / "high", monkeypatch, "cid-462-high", decision_on=True,
        retrieve=_high_retrieve)
    assert "would_evidence_gap" not in row_high
    assert row_high.get("evidence_confidence") == 1.0
    assert row_high.get("evidence_count") == 1
    # 默认阈值占位来自 config（不是散落魔法数）
    assert config.M49448_EVIDENCE_MIN == 0.5


# ================================================================ T07
def test_t07_would_evidence_gap_does_not_clobber_action_anomaly(tmp_path, monkeypatch):
    _low_retrieve = lambda _q: [{"id": "u1", "source": "local_knowledge_retrieve",
                                 "summary": "未验证证据", "unverified": True}]
    _orig = AD.reconcile_trace_fields

    def _with_anomaly(frame, result, **kwargs):
        out = _orig(frame, result, **kwargs)
        out["action_anomaly"] = "intent_method_mismatch"
        return out

    def _patch():
        monkeypatch.setattr(AD, "reconcile_trace_fields", _with_anomaly)

    _iw, _payload, row, _out = _run_observe_cycle(
        tmp_path, monkeypatch, "cid-462-anom", decision_on=True,
        retrieve=_low_retrieve, monkeypatch_reconcile=_patch)
    assert row.get("would_evidence_gap") is True
    assert row.get("action_anomaly") == "intent_method_mismatch"
    assert "would_rewrite" not in row and "honest_reason" not in row


# ================================================================ T08
def test_t08_decision_off_with_backfill_on_no_gap_marker(tmp_path, monkeypatch):
    _low_retrieve = lambda _q: [{"id": "u1", "source": "local_knowledge_retrieve",
                                 "summary": "未验证证据", "unverified": True}]
    _iw, _payload, row, _out = _run_observe_cycle(
        tmp_path, monkeypatch, "cid-462-cdoff", decision_on=False,
        retrieve=_low_retrieve)
    assert "would_evidence_gap" not in row
    # 既有 WP2 回填 trace 行为仍在（仅保留 evidence_confidence 等）
    assert row.get("evidence_confidence") == 0.0
    assert row.get("execution_confidence") == 1.0


# ================================================================ T09
def test_t09_control_coverage_provider_calls_and_gate_hits():
    """应检 N / 实检 M：逐条核对 provider 调用次数与门控命中次数。"""
    import config as _cfg
    _old_cd = _cfg.ENABLE_M49448_CONFIDENCE_DECISION
    _old_fill = _cfg.ENABLE_M49448_EXECUTION_FILL
    cases = [
        # (decision, fill, exec, unc, clarify, expect_status, expect_calls, expect_gate)
        (False, False, 0.0, ["executor_unavailable"], False, "ok", 1, 0),
        (True, False, 0.0, ["executor_unavailable"], False, "unsupported", 0, 1),
        (True, True, 0.0, [], False, "unsupported", 0, 1),
        (True, False, 0.0, [], False, "ok", 1, 0),
        (True, True, 1.0, [], False, "ok", 1, 0),
        (True, True, 0.0, ["executor_unavailable"], True, "needs_clarify", 0, 0),
    ]
    n_checked = 0
    gate_hits = 0
    for idx, (cd, fill, ex, unc, clar, st, nc, gate) in enumerate(cases):
        _cfg.ENABLE_M49448_CONFIDENCE_DECISION = cd
        _cfg.ENABLE_M49448_EXECUTION_FILL = fill
        _f = _mk_frame(exec_conf=ex, uncertainties=unc,
                       needs_clarification=clar, evidence_needs=[])
        calls = []
        try:
            _r = AD.dispatch(_f, _plan(_f), f"cid-462-ctl-{idx}", providers={
                "local_knowledge_retrieve": lambda: calls.append("x") or [
                    {"id": "k", "summary": "命中"}]})
            n_checked += 1
            assert _r["status"] == st, (idx, _r["status"], st)
            assert len(calls) == nc, (idx, len(calls), nc)
            if _r["status"] == "unsupported" and _r["gap"] == "executor_unavailable":
                gate_hits += 1
            assert gate_hits == sum(1 for c in cases[:idx + 1] if c[7] == 1), idx
        finally:
            pass
    _cfg.ENABLE_M49448_CONFIDENCE_DECISION = _old_cd
    _cfg.ENABLE_M49448_EXECUTION_FILL = _old_fill
    assert n_checked == len(cases) == 6
    assert gate_hits == sum(1 for c in cases if c[7] == 1) == 2
