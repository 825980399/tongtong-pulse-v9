# -*- coding: utf-8 -*-
"""493.408 WP-C2：CapabilityPlan 只读执行 + PulseSelfReport + self_report/code_reasoning handler 实弹。"""
from __future__ import annotations

import copy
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
from nucleus import capability_plan as CP
from nucleus import dialogue_process_trace as TR
from nucleus import dialogue_state_view as DV
from organs.brain import PulseSelfReport as PSR
from organs.brain.PulseInnerWorld import PulseInnerWorld as IW


@pytest.fixture(autouse=True)
def _reset458(monkeypatch):
    monkeypatch.setattr(IW, "_M458_LIVE_WINDOW", [])
    monkeypatch.setattr(IW, "_M458_LIVE_TRIPPED", False)
    monkeypatch.setattr(IW, "_M458_LIVE_TRIP_REASON", "")
    yield


# ---------------------------------------------------------------- 公共构造
def _step(cap, sid="s1", goal_id="g1", **over):
    _s = {
        "step_id": sid,
        "goal_id": goal_id,
        "capability_id": cap,
        "read_only": True,
        "on_failure": "skip_step",
    }
    _s.update(over)
    return _s


def _mk_plan(steps, frame_id="sf_m49408_tc", plan_id=None):
    return {
        "schema_version": CP.SCHEMA_VERSION,
        "plan_id": plan_id or f"cp_{frame_id}",
        "frame_id": frame_id,
        "status": "shadow_ready",
        "steps": steps,
    }


def _mk_iw(node_pool=None, inspector=None):
    _iw = IW.__new__(IW)
    _iw._log = lambda *a, **k: None
    _iw._inference_count = 0
    _iw._cache_calls = []
    _iw._cache_inference = lambda *a, **k: _iw._cache_calls.append((a, k))
    _iw._trace_calls = []
    _iw._trace_inference = lambda *a, **k: _iw._trace_calls.append((a, k))
    _iw._emit_calls = []
    _iw._emit = lambda *a, **k: _iw._emit_calls.append((a, k))
    _iw._m457_sample_write = lambda *a, **k: None
    _iw._m269_lookup_experience = lambda q: None
    _iw._ir_try_explicit_search = lambda ctx: None
    _iw._detector_calls = []
    def _det(ctx):
        _iw._detector_calls.append(getattr(ctx, "question", ""))
        return {"status": "orig_chain", "answer": "旧链"}
    _iw._ir_run_detectors = _det
    _iw.node_pool = node_pool
    _iw._self_inspector = inspector
    return _iw


def _ctx(question="q", intent="元认知报告", cid="cid:408:1", memory="", user="小林"):
    return SimpleNamespace(
        question=question,
        correlation_id=cid,
        user_name=user,
        payload={"strategy_context": {"qica_intent_type": intent}},
        _memory_context=memory,
        _reasoning_start_time=time.time(),
        _question_complexity=0.3,
    )


def _enable_live(monkeypatch, *, scope="self_report", pct=100):
    monkeypatch.setattr(config, "ENABLE_M458_HANDLER_LIVE", True, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_SCOPE", scope, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", pct, raising=False)


# ================================================================ TC1
def test_tc1_capability_plan_normal_order_ids_and_unchanged_input():
    _order = []
    def _p(cap, items):
        def _fn():
            _order.append(cap)
            return items
        return _fn
    plan = _mk_plan([
        _step("legs_learn_log", "s1", on_failure="skip_step"),
        _step("self_awareness", "s2", on_failure="skip_step"),
        _step("code_learning_stats", "s3", on_failure="skip_step"),
    ])
    before = copy.deepcopy(plan)
    providers = {
        "legs_learn_log": _p("legs_learn_log", [{"id": "e1", "x": 1}, "bad-item", {"val": 2}]),
        "self_awareness": _p("self_awareness", [{"id": "e2"}]),
        "code_learning_stats": _p("code_learning_stats", [{"id": "e3"}]),
    }
    res = CP.execute_readonly_plan(plan, providers=providers, context={})
    assert res["plan_id"] == "cp_sf_m49408_tc"
    assert res["status"] == "ok"
    assert _order == ["legs_learn_log", "self_awareness", "code_learning_stats"]
    assert [s["status"] for s in res["steps"]] == ["ok", "ok", "ok"]
    assert [s["capability_id"] for s in res["steps"]] == [
        "legs_learn_log", "self_awareness", "code_learning_stats"]
    assert res["steps"][0]["evidence_ids"] == ["e1", "legs_learn_log:1"]
    assert res["steps"][0]["evidence"] == [{"id": "e1", "x": 1}, {"val": 2}]
    assert res["evidence_ids"] == ["e1", "legs_learn_log:1", "e2", "e3"]
    assert res["truthful_gaps"] == [] and res["external_unverified"] is False
    assert set(res.keys()) == {"plan_id", "status", "steps", "evidence_ids",
                               "truthful_gaps", "external_unverified", "elapsed_ms"}
    assert set(res["steps"][0].keys()) == {"step_id", "capability_id", "status",
                                           "evidence", "evidence_ids", "gap",
                                           "elapsed_ms", "external_unverified"}
    assert plan == before, "不得修改传入 plan"


def test_tc1_capability_plan_missing_provider_and_empty_evidence():
    plan = _mk_plan([_step("legs_learn_log", "s1"), _step("self_awareness", "s2")])
    res = CP.execute_readonly_plan(plan, providers={}, context={})
    assert res["status"] == "all_gap"
    assert res["steps"][0]["status"] == "truthful_gap"
    assert res["steps"][0]["gap"] == "provider_missing"
    assert res["truthful_gaps"] == ["provider_missing", "provider_missing"]
    for _ret in ([], {"not": "list"}, [1, "x", None], ({"id": "tuple"},)):
        _p2 = _mk_plan([_step("legs_learn_log", "s1")])
        _r2 = CP.execute_readonly_plan(
            _p2, providers={"legs_learn_log": lambda _r=_ret: _r}, context={})
        assert _r2["steps"][0]["status"] == "truthful_gap"
        assert _r2["steps"][0]["gap"] == "empty_evidence"
        assert _r2["status"] == "all_gap"


def test_tc1_capability_plan_exception_skip_abort_fallback():
    # skip_step：异常 → failed，下一步继续
    plan = _mk_plan([
        _step("legs_learn_log", "s1", on_failure="skip_step"),
        _step("self_awareness", "s2", on_failure="skip_step"),
    ])
    calls = []
    def _boom():
        calls.append("boom")
        raise ValueError("bad")
    def _ok():
        calls.append("ok")
        return [{"id": "ok1"}]
    res = CP.execute_readonly_plan(plan, providers={
        "legs_learn_log": _boom, "self_awareness": _ok}, context={})
    assert calls == ["boom", "ok"]
    assert res["status"] == "partial"
    assert res["steps"][0]["status"] == "failed"
    assert res["steps"][0]["gap"] == "provider_error:ValueError"
    assert res["steps"][1]["status"] == "ok"
    assert res["steps"][0]["evidence_ids"] == []

    # abort：当前步后停止，余步 skipped_abort，后续 provider 不调
    calls2 = []
    plan2 = _mk_plan([
        _step("legs_learn_log", "s1", on_failure="abort"),
        _step("self_awareness", "s2", on_failure="skip_step"),
    ])
    res2 = CP.execute_readonly_plan(plan2, providers={
        "legs_learn_log": lambda: (_ for _ in ()).throw(RuntimeError("x")),
        "self_awareness": lambda: calls2.append("called") or [{"id": "z"}],
    }, context={})
    assert res2["status"] == "aborted"
    assert res2["steps"][0]["status"] == "failed"
    assert res2["steps"][0]["gap"] == "provider_error:RuntimeError"
    assert res2["steps"][1]["status"] == "skipped_abort"
    assert calls2 == []

    # fallback_truthful_gap：异常归一 truthful_gap 保留 gap
    plan3 = _mk_plan([_step("legs_learn_log", "s1", on_failure="fallback_truthful_gap")])
    res3 = CP.execute_readonly_plan(
        plan3, providers={"legs_learn_log": lambda: 1 / 0}, context={})
    assert res3["status"] == "all_gap"
    assert res3["steps"][0]["status"] == "truthful_gap"
    assert res3["steps"][0]["gap"] == "provider_error:ZeroDivisionError"
    assert res3["truthful_gaps"] == ["provider_error:ZeroDivisionError"]


def test_tc1_capability_plan_preconditions_context_gate():
    plan = _mk_plan([
        _step("legs_learn_log", "s1", preconditions=["memory_context", "user_ok"],
              on_failure="skip_step"),
    ])
    calls = []
    prov = {"legs_learn_log": lambda: calls.append("p") or [{"id": "e"}]}
    res = CP.execute_readonly_plan(plan, providers=prov, context={"memory_context": "有"})
    assert calls == []
    assert res["steps"][0]["status"] == "precondition_failed"
    assert res["steps"][0]["gap"] == "precondition:user_ok"
    res2 = CP.execute_readonly_plan(
        plan, providers=prov, context={"memory_context": "有", "user_ok": True})
    assert calls == ["p"]
    assert res2["steps"][0]["status"] == "ok"
    assert res2["status"] == "ok"


def test_tc1_capability_plan_readonly_and_external_blocked_no_provider_call():
    _calls = []
    def _prov(cap):
        def _fn():
            _calls.append(cap)
            return [{"id": cap}]
        return _fn
    plan = _mk_plan([
        _step("legs_learn_log", "s1", read_only=False, on_failure="skip_step"),
        _step("external_search", "s2", read_only=True, on_failure="skip_step"),
        _step("tool_execute", "s3", read_only=True, on_failure="skip_step"),
        _step("self_awareness", "s4", read_only=True, on_failure="skip_step"),
    ])
    res = CP.execute_readonly_plan(plan, providers={
        "legs_learn_log": _prov("legs_learn_log"),
        "external_search": _prov("external_search"),
        "tool_execute": _prov("tool_execute"),
        "self_awareness": _prov("self_awareness"),
    }, context={})
    assert _calls == ["self_awareness"]
    assert [s["status"] for s in res["steps"][:3]] == [
        "blocked_not_allowed", "blocked_not_allowed", "blocked_not_allowed"]
    assert all(s["gap"] == "read_only_required" for s in res["steps"][:3])
    assert [s["evidence_ids"] for s in res["steps"][:3]] == [[], [], []]
    assert res["steps"][3]["status"] == "ok"
    assert res["status"] == "partial"
    assert res["truthful_gaps"].count("read_only_required") == 3


def test_tc1_capability_plan_timeout_normalized_and_plain():
    def _slow():
        time.sleep(0.02)
        return [{"id": "slow"}]
    plan = _mk_plan([_step("legs_learn_log", "s1", timeout_ms=1,
                           on_failure="fallback_truthful_gap")])
    res = CP.execute_readonly_plan(plan, providers={"legs_learn_log": _slow}, context={})
    assert res["steps"][0]["status"] == "truthful_gap"
    assert res["steps"][0]["gap"] == "timeout"
    assert "timeout" in res["truthful_gaps"][0]
    assert res["status"] == "all_gap"
    plan2 = _mk_plan([_step("legs_learn_log", "s1", timeout_ms=1,
                            on_failure="skip_step")])
    res2 = CP.execute_readonly_plan(plan2, providers={"legs_learn_log": _slow}, context={})
    assert res2["steps"][0]["status"] == "timeout"
    assert res2["steps"][0]["gap"] == "timeout"


def test_tc1_capability_plan_external_unverified_passthrough_and_invalid_plan():
    plan = _mk_plan([
        _step("legs_learn_log", "s1", on_failure="skip_step"),
        _step("self_awareness", "s2", on_failure="skip_step"),
    ])
    res = CP.execute_readonly_plan(plan, providers={
        "legs_learn_log": lambda: [{"id": "ext", "external_unverified": True,
                                    "extra": "keep"}],
        "self_awareness": lambda: [{"id": "loc", "external_unverified": False}],
    }, context={})
    assert res["steps"][0]["external_unverified"] is True
    assert res["steps"][0]["evidence"][0]["extra"] == "keep"
    assert res["steps"][1]["external_unverified"] is False
    assert res["external_unverified"] is True
    assert res["status"] == "ok"
    # 非法 plan → invalid_plan 且不调 provider
    called = []
    bad = {"schema_version": "wrong", "plan_id": "cp_bad", "frame_id": "bad",
           "status": "shadow_ready", "steps": [_step("legs_learn_log")]}
    out = CP.execute_readonly_plan(bad, providers={
        "legs_learn_log": lambda: called.append(1) or [{"id": "no"}]}, context={})
    assert out["status"] == "invalid_plan"
    assert out["steps"] == [] and out["evidence_ids"] == []
    assert out["external_unverified"] is False and out["elapsed_ms"] == 0.0
    assert out["plan_id"] == "cp_bad"
    assert out["truthful_gaps"] and isinstance(out["truthful_gaps"][0], str)
    assert called == []
    assert CP.execute_readonly_plan("not-dict")["status"] == "invalid_plan"


def test_tc1_capability_plan_max_steps_truncation():
    calls = []
    def _mk(cap):
        return lambda: calls.append(cap) or [{"id": cap}]
    plan = _mk_plan([
        _step("legs_learn_log", "s1"), _step("self_awareness", "s2"),
        _step("code_learning_stats", "s3"),
    ])
    res = CP.execute_readonly_plan(plan, providers={
        "legs_learn_log": _mk("legs_learn_log"),
        "self_awareness": _mk("self_awareness"),
        "code_learning_stats": _mk("code_learning_stats"),
    }, context={}, max_steps=2)
    assert len(res["steps"]) == 2
    assert calls == ["legs_learn_log", "self_awareness"]
    assert any("max_steps" in g for g in res["truthful_gaps"])
    assert res["status"] == "ok"
    assert res["steps"][0]["step_id"] == "s1" and res["steps"][1]["step_id"] == "s2"


# ================================================================ TC2
def test_tc2_pulse_selfreport_providers_and_answer(tmp_path, monkeypatch):
    now = time.time()
    legs_path = tmp_path / "legs_learn_log.json"
    legs_data = [
        {"timestamp": now - 3600, "direction": "听", "source": "知识",
         "content_preview": "新学条目A " + "长" * 120, "extra": "e"},
        {"timestamp": now - 86400 * 2, "direction": "说", "source": "对话",
         "content_preview": "两天前条目B"},
        {"timestamp": now - 86400 * 40, "direction": "听", "source": "旧",
         "content_preview": "超期条目"},
    ]
    legs_path.write_text(json.dumps(legs_data, ensure_ascii=False), encoding="utf-8")
    before = legs_path.read_bytes()
    legs_ev = PSR.legs_learn_provider(days=30, limit=20, learn_log_path=str(legs_path))
    assert len(legs_ev) == 2
    assert legs_ev[0]["source"] == "legs_learn_log"
    assert legs_ev[0]["path"] == str(legs_path)
    assert legs_ev[0]["id"].startswith("legs:")
    assert len(legs_ev[0]["summary"]) == 100
    assert set(legs_ev[0].keys()) == {"id", "source", "path", "payload",
                                      "timestamp", "summary"}
    assert legs_ev[0]["payload"]["content_preview"].startswith("新学条目A")
    assert legs_path.read_bytes() == before
    assert PSR.legs_learn_provider(days=30, limit=20,
                                   learn_log_path=str(tmp_path / "missing.json")) == []

    class _NodePool:
        def __init__(self):
            self.calls = []
        def query(self, evol_level=None, space_path_prefix=None, limit=100):
            self.calls.append((evol_level, space_path_prefix, limit))
            if evol_level == "L2":
                return [
                    {"node_id": "n1", "space_path": "/自我理解/代码/A",
                     "value": "实现登录接口", "timestamp": now - 500},
                    {"node_id": "n2", "space_path": "/自我理解/代码/B",
                     "value": "修复缓存问题", "timestamp": now - 50},
                ]
            return [
                SimpleNamespace(node_id="n3", space_path="/自我理解/代码/C",
                                value="类型注解补齐", timestamp=now - 10),
                {"node_id": "n1", "space_path": "/自我理解/代码/A",
                 "value": "重复节点应去重", "timestamp": now - 400},
                {"node_id": "n4", "space_path": "/自我理解/代码/D",
                 "value": "无时间戳节点", "timestamp": None},
            ]
    npool = _NodePool()
    code_ev = PSR.code_learning_provider(npool, limit=20)
    assert npool.calls == [("L2", "/自我理解/代码", 20), ("L3", "/自我理解/代码", 20)]
    assert [e["payload"]["node_id"] for e in code_ev] == ["n3", "n2", "n1", "n4"]
    assert code_ev[-1]["timestamp"] is None
    assert all(e["source"] == "code_learning_stats" for e in code_ev)
    assert code_ev[0]["path"] == "/自我理解/代码/C"
    assert code_ev[0]["summary"] == "类型注解补齐"
    assert len(code_ev[0]["summary"]) <= 100
    assert set(code_ev[0]["payload"].keys()) == {"node_id", "space_path",
                                                 "value", "timestamp"}
    assert PSR.code_learning_provider(None) == []
    assert PSR.code_learning_provider(object()) == []

    class _RaisingL3Pool:
        def query(self, evol_level=None, space_path_prefix=None, limit=100):
            if evol_level == "L3":
                raise RuntimeError("L3 down")
            return [{"node_id": "ok", "space_path": "/自我理解/代码/OK",
                     "value": "仍然返回", "timestamp": now}]
    _r = PSR.code_learning_provider(_RaisingL3Pool(), limit=5)
    assert len(_r) == 1 and _r[0]["path"] == "/自我理解/代码/OK"

    _insp_calls = []
    issues = [
        {"file": "organs/brain/C.py", "line": 33, "type": "trace_distortion",
         "severity": "low", "description": "轨迹被失真"},
        {"file": "organs/brain/D.py", "line": 44, "type": "print_debug",
         "severity": "info", "description": "调试输出信息"},
        {"file": "organs/brain/A.py", "line": 11, "type": "hardcoded_template",
         "severity": "high", "description": "发现硬编码模板"},
        {"file": "organs/brain/B.py", "line": 22, "type": "unknown_type",
         "severity": "medium", "description": "覆盖主链顺序"},
        {"file": "organs/brain/C.py", "line": 33, "type": "trace_distortion",
         "severity": "low", "description": "轨迹被失真（重复行）"},
        "非dict坏项",
    ]
    class _Inspector:
        def detect_code_issues(self, target_organs=None, min_severity=None):
            # ★493.408补正 B1：模拟真实 API 定向扫描无视 min_severity，
            #   原样返回 low/info 且 low 排在 high 前面、含重复行。
            _insp_calls.append((list(target_organs or []), min_severity))
            return issues
    insp = _Inspector()
    defects = PSR.self_awareness_provider(
        insp, target_organs=("PulseInnerWorld", "PulseCortex",
                             "PulseSemanticComprehension"))
    assert _insp_calls == [(
        ["PulseInnerWorld", "PulseCortex", "PulseSemanticComprehension"], "medium")]
    assert len(defects) == 2, "仅 high/medium 生成证据；low/info/非dict 必须过滤"
    assert [d["path"] for d in defects] == [
        "organs/brain/A.py:11", "organs/brain/B.py:22"]
    assert defects[0]["id"] == "self_awareness:organs/brain/A.py:11:hardcoded_template"
    assert defects[0]["payload"] == {
        "issue_type": "hardcoded_template", "severity": "P0",
        "description": "发现硬编码模板"}
    assert defects[1]["payload"]["severity"] == "P1"
    assert defects[1]["payload"]["issue_type"] == "overwrite_main_chain"
    assert all(d["payload"]["severity"] in ("P0", "P1") for d in defects)
    _defects_json = json.dumps(defects, ensure_ascii=False)
    assert "C.py:33" not in _defects_json and "D.py:44" not in _defects_json
    assert "low" not in _defects_json and "info" not in _defects_json
    assert all(d["source"] == "self_awareness" and d["timestamp"] is None
               for d in defects)
    assert all(len(d["summary"]) <= 100 for d in defects)
    # limit 是过滤后保留条目的上限：前面的 low/info 不得挤掉后面的 high
    _lim1 = PSR.self_awareness_provider(insp, limit=1)
    assert len(_lim1) == 1 and _lim1[0]["path"] == "organs/brain/A.py:11"
    _lim2 = PSR.self_awareness_provider(insp, limit=2)
    assert [d["path"] for d in _lim2] == [
        "organs/brain/A.py:11", "organs/brain/B.py:22"]
    assert len(PSR.self_awareness_provider(insp, limit=10)) == 2
    assert PSR.self_awareness_provider(None) == []
    assert PSR.self_awareness_provider(object()) == []

    # 缺失/空/未知 severity → 按 medium 保留并映射 P1（不产生 P2）
    class _MissingSevInspector:
        def detect_code_issues(self, target_organs=None, min_severity=None):
            return [
                {"file": "organs/brain/M.py", "line": 7, "type": "other",
                 "description": "缺失 severity"},
                {"file": "organs/brain/N.py", "line": 8, "type": "other",
                 "severity": "weird", "description": "未知 severity"},
                {"file": "organs/brain/O.py", "line": 9, "type": "other",
                 "severity": "", "description": "空 severity"},
            ]
    _missing_sev = PSR.self_awareness_provider(_MissingSevInspector())
    assert len(_missing_sev) == 3
    assert all(d["payload"]["severity"] == "P1" for d in _missing_sev)

    # 新增场景：只有 low/info 数据 → provider 返回 []，答案诚实说未发现且不出现 low 锚点
    class _LowInfoInspector:
        def detect_code_issues(self, target_organs=None, min_severity=None):
            return [
                {"file": "organs/brain/LowOnly.py", "line": 51,
                 "type": "print_debug", "severity": "low",
                 "description": "低级别打印"},
                {"file": "organs/brain/InfoOnly.py", "line": 52,
                 "type": "status_request_duplicate", "severity": "info",
                 "description": "信息级重复"},
            ]
    _low_defects = PSR.self_awareness_provider(_LowInfoInspector())
    assert _low_defects == []
    low_plan_result = {
        "plan_id": "cp_low_only_408",
        "status": "all_gap",
        "steps": [
            {"step_id": "s1", "capability_id": "self_awareness",
             "status": "truthful_gap", "evidence": _low_defects,
             "evidence_ids": [], "gap": "empty_evidence",
             "elapsed_ms": 0.0, "external_unverified": False},
        ],
        "evidence_ids": [],
        "truthful_gaps": ["empty_evidence"],
        "external_unverified": False,
        "elapsed_ms": 0.0,
    }
    low_ans = PSR.build_self_report_answer("q", low_plan_result, days=30)
    assert "二、推理/代码自审缺陷（SelfInspector medium+）" in low_ans
    assert "本次自审未发现 medium 及以上代码缺陷（或 SelfInspector 未启用/无结果）" in low_ans
    assert "LowOnly.py" not in low_ans and "InfoOnly.py" not in low_ans
    assert ".py:" not in low_ans
    for _w in ("递进式深度思考", "广度思考", "前提追问", "三轮递进"):
        assert _w not in low_ans

    class _BadInspector:
        def detect_code_issues(self, target_organs=None, min_severity=None):
            raise RuntimeError("inspector down")
    assert PSR.self_awareness_provider(_BadInspector()) == []

    # 组合 plan_result 真拼装答案
    plan_result = {
        "plan_id": "cp_sf_m49408_self_report",
        "status": "partial",
        "steps": [
            {"step_id": "s1", "capability_id": "legs_learn_log",
             "status": "ok", "evidence": legs_ev, "evidence_ids": [],
             "gap": "", "elapsed_ms": 1.0, "external_unverified": False},
            {"step_id": "s2", "capability_id": "code_learning_stats",
             "status": "ok", "evidence": code_ev, "evidence_ids": [],
             "gap": "", "elapsed_ms": 1.0, "external_unverified": False},
            {"step_id": "s3", "capability_id": "self_awareness",
             "status": "ok", "evidence": defects, "evidence_ids": [],
             "gap": "", "elapsed_ms": 1.0, "external_unverified": False},
        ],
        "evidence_ids": [],
        "truthful_gaps": ["provider_missing"],
        "external_unverified": False,
        "elapsed_ms": 3.0,
    }
    ans = PSR.build_self_report_answer("最近学得怎么样", plan_result, days=30)
    assert "[自审报告]" in ans
    assert "一、最近学习情况（最近30天）" in ans
    assert "二、推理/代码自审缺陷（SelfInspector medium+）" in ans
    assert "legs_learn_log）：共 2 条" in ans
    assert "code_learning_stats）：共 4 条" in ans
    assert "organs/brain/A.py:11 [P0] hardcoded_template: 发现硬编码模板" in ans
    assert "organs/brain/B.py:22 [P1] overwrite_main_chain: 覆盖主链顺序" in ans
    assert "organs/brain/C.py:33 [P2] trace_distortion: 轨迹被失真" not in ans
    assert "C.py:33" not in ans and "D.py:44" not in ans
    assert "[P2]" not in ans
    _defect_lines = [ln for ln in ans.splitlines()
                     if ln.startswith("- organs/brain/")]
    assert len(_defect_lines) == 2, _defect_lines
    assert "证据缺口：provider_missing" in ans
    for _w in ("递进式深度思考", "广度思考", "前提追问", "三轮递进"):
        assert _w not in ans

    # 全空数据诚实缺口，不编造 file:line
    empty_plan_result = CP.execute_readonly_plan(
        CP.build_shadow_plan({
            "frame_id": "sf_empty408",
            "goals": [{"goal_id": "g1", "goal_type": "learn_about", "statement": "q"},
                      {"goal_id": "g2", "goal_type": "analyze_defect", "statement": "q"}],
        }),
        providers={
            "legs_learn_log": lambda: PSR.legs_learn_provider(
                days=30, limit=20, learn_log_path=str(tmp_path / "nope.json")),
            "code_learning_stats": lambda: PSR.code_learning_provider(None),
            "self_awareness": lambda: PSR.self_awareness_provider(None),
        }, context={})
    empty_ans = PSR.build_self_report_answer("q", empty_plan_result, days=30)
    assert "最近30天无记录" in empty_ans
    assert "无代码学习节点" in empty_ans
    assert "本次自审未发现 medium 及以上代码缺陷" in empty_ans
    assert "证据缺口：" in empty_ans and "provider_missing" in empty_ans
    assert ".py:" not in empty_ans
    for _w in ("递进式深度思考", "广度思考", "前提追问", "三轮递进"):
        assert _w not in empty_ans

    # extract_code_evidence 真从文本抽取
    text = ('报错在 organs/brain/A.py:11，关联 File "nucleus/B.py", line 22；'
            '配置见 config.py:33，重复 organs/brain/A.py:11')
    ev = PSR.extract_code_evidence("这个函数报错", text, limit=3)
    assert [(x["path"], x["line"]) for x in ev] == [
        ("organs/brain/A.py", 11), ("nucleus/B.py", 22), ("config.py", 33)]
    assert all(isinstance(x["line"], int) and len(x["snippet"]) <= 120
               and set(x.keys()) == {"path", "line", "snippet"} for x in ev)
    assert PSR.extract_code_evidence("这个函数报错", "没有任何锚点的描述") == []
    assert len(PSR.extract_code_evidence("q", "a.py:1 b.py:2 c.py:3", limit=2)) == 2

    # code_reasoning 答案
    ce = PSR.extract_code_evidence("q", "a.py:1 和 b.py:2", limit=3)
    ca = PSR.build_code_reasoning_answer("q", ce, code_evidence_count=1)
    assert "[代码推理·本地证据]" in ca
    assert "a.py:1" in ca and "b.py:2" in ca
    assert "未调用外部模型" in ca
    for _w in ("递进式深度思考", "广度思考", "前提追问", "三轮递进"):
        assert _w not in ca
    honest = PSR.build_code_reasoning_answer("q", ce, code_evidence_count=0)
    assert honest == "该问题缺少代码上下文，我无法做代码类推理。"
    assert PSR.build_code_reasoning_answer("q", [], code_evidence_count=3) == honest
    for _w in ("递进式深度思考", "广度思考", "前提追问", "三轮递进"):
        assert _w not in honest


# ================================================================ TC3
class _LiveNodePool:
    def __init__(self):
        self.query_n = 0
    def query(self, evol_level=None, space_path_prefix=None, limit=100):
        self.query_n += 1
        if evol_level == "L2":
            return [{"node_id": "code-n1", "space_path": "/自我理解/代码/模块",
                     "value": "实现只读自审节点", "timestamp": time.time() - 10}]
        return []


class _LiveInspector:
    def __init__(self):
        self.detect_n = 0
    def detect_code_issues(self, target_organs=None, min_severity=None):
        self.detect_n += 1
        return [
            {"file": "organs/brain/PulseA.py", "line": 11,
             "type": "hardcoded_template", "severity": "high",
             "description": "硬编码模板问题"},
            {"file": "organs/brain/PulseB.py", "line": 22,
             "type": "trace_distortion", "severity": "medium",
             "description": "trace 失真问题"},
            {"file": "organs/brain/PulseC.py", "line": 33,
             "type": "missing_handler", "severity": "medium",
             "description": "缺失 handler 问题"},
        ]


def test_tc3_self_report_handler_real_chain(tmp_path, monkeypatch):
    _enable_live(monkeypatch, scope="self_report", pct=100)
    legs_path = tmp_path / "legs_learn_log.json"
    now = time.time()
    legs_path.write_text(json.dumps([
        {"timestamp": now - 300, "direction": "听", "source": "知识",
         "content_preview": "最近学到的只读证据"},
    ], ensure_ascii=False), encoding="utf-8")
    _orig_legs = PSR.legs_learn_provider
    def _tmp_legs(days=30, limit=20, learn_log_path=None):
        return _orig_legs(days=days, limit=limit, learn_log_path=str(legs_path))
    monkeypatch.setattr(PSR, "legs_learn_provider", _tmp_legs)
    npool = _LiveNodePool()
    insp = _LiveInspector()
    iw = _mk_iw(node_pool=npool, inspector=insp)
    stamps = []
    monkeypatch.setattr(TR, "stamp", lambda cid, **kw: stamps.append((cid, kw)))
    ctx = _ctx(question="你最近运行和学习得怎么样？", intent="元认知报告",
               cid="dlg:408:self", user="小林")
    res = iw._m456_request_core(ctx, {})
    assert res and res["status"] == "self_report", res
    assert res["method"] == "self_report"
    assert res["answer"] == res["answer"] and "一、最近学习情况（最近30天）" in res["answer"]
    assert "二、推理/代码自审缺陷（SelfInspector medium+）" in res["answer"]
    for _loc in ("organs/brain/PulseA.py:11", "organs/brain/PulseB.py:22",
                 "organs/brain/PulseC.py:33"):
        assert _loc in res["answer"]
    assert "最近学到的只读证据" in res["answer"]
    assert isinstance(res.get("evidence_ids"), list) and res["evidence_ids"]
    assert iw._detector_calls == [], "命中 handler 不得再走 detector 链"
    assert stamps, "必须写 trace stamp"
    assert stamps[-1][1]["would_handler"] == "self_report"
    assert stamps[-1][1]["handled_by"] == "self_report"
    assert stamps[-1][1]["method"] == "self_report"
    assert iw._trace_calls and iw._trace_calls[-1][0][2] == "self_report"
    assert iw._trace_calls[-1][0][3] == 0.82
    assert iw._trace_calls[-1][1]["tuning_hint"] == "M458 handler实弹"
    assert iw._inference_count == 1 and len(iw._cache_calls) == 1
    assert len(iw._emit_calls) == 1
    _ev, _payload = iw._emit_calls[0][0][0], iw._emit_calls[0][0][1]
    assert str(_ev).lower().endswith("result")
    assert _payload["method"] == "self_report"
    assert _payload["source"] == "inner_world"
    assert _payload["evidence_ids"] == res["evidence_ids"]
    assert _payload["capability_plan_id"] == "cp_sf_m49408_self_report"
    assert npool.query_n >= 2 and insp.detect_n == 1
    assert DV.answer_source_of("inner_world", "self_report") == "local"
    assert DV.answer_source_of("inner_world", "code_reasoning") == "local"
    for _w in ("递进式深度思考", "广度思考", "前提追问", "三轮递进"):
        assert _w not in res["answer"]


def test_tc3_code_reasoning_handler_real_chain_and_honest_no_anchor(monkeypatch):
    _enable_live(monkeypatch, scope="code_reasoning", pct=100)
    iw = _mk_iw()
    stamps = []
    monkeypatch.setattr(TR, "stamp", lambda cid, **kw: stamps.append((cid, kw)))
    mem = ('报错堆栈在 organs/brain/PulseInnerWorld.py:12 附近，'
           '另一个在 nucleus/capability_plan.py:34，配置见 config.py:56。')
    ctx = _ctx(question="这个函数报错怎么修？", intent="技术推理",
               cid="dlg:408:code", memory=mem, user="小林")
    res = iw._m456_request_core(ctx, {})
    assert res and res["status"] == "code_reasoning", res
    assert res["method"] == "code_reasoning"
    assert "[代码推理·本地证据]" in res["answer"]
    for _loc in ("organs/brain/PulseInnerWorld.py:12",
                 "nucleus/capability_plan.py:34", "config.py:56"):
        assert _loc in res["answer"]
    assert "未调用外部模型" in res["answer"]
    assert iw._detector_calls == []
    assert stamps[-1][1]["would_handler"] == "code_reasoning"
    assert stamps[-1][1]["handled_by"] == "code_reasoning"
    assert stamps[-1][1]["method"] == "code_reasoning"
    assert iw._trace_calls[-1][0][2] == "code_reasoning"
    assert iw._emit_calls[0][0][1]["method"] == "code_reasoning"
    assert iw._emit_calls[0][0][1]["source"] == "inner_world"
    assert "evidence_ids" not in iw._emit_calls[0][0][1]
    assert DV.answer_source_of("inner_world", "code_reasoning") == "local"

    # 技术推理+代码词但无锚点 → 固定诚实句，不伪造锚点，仍算 handler 成功
    iw2 = _mk_iw()
    stamps2 = []
    monkeypatch.setattr(TR, "stamp", lambda cid, **kw: stamps2.append((cid, kw)))
    ctx2 = _ctx(question="这个函数报错怎么修？", intent="技术推理",
                cid="dlg:408:noanchor", memory="大概是逻辑问题，没有文件位置。")
    res2 = iw2._m456_request_core(ctx2, {})
    assert res2 and res2["status"] == "code_reasoning", res2
    assert res2["answer"] == "该问题缺少代码上下文，我无法做代码类推理。"
    assert ".py:" not in res2["answer"]
    assert iw2._detector_calls == []
    assert stamps2[-1][1]["handled_by"] == "code_reasoning"
    assert iw2._trace_calls[-1][0][2] == "code_reasoning"
    assert DV.answer_source_of("inner_world", "code_reasoning") == "local"


# ================================================================ TC4
def test_tc4_default_off_zero_change_and_no_poison_read(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M458_HANDLER_LIVE", False, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", 0, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_SCOPE", "self_report", raising=False)
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.M458_HANDLER_LIVE_PCT == 0
    assert config.M458_HANDLER_LIVE_SCOPE == "self_report"

    _touches = []
    class _PoisonPool:
        def query(self, *a, **k):
            _touches.append("node_pool.query")
            raise AssertionError("default-off 不得读取 node_pool")
    class _PoisonInspector:
        def detect_code_issues(self, *a, **k):
            _touches.append("inspector.detect")
            raise AssertionError("default-off 不得读取 self_inspector")
    iw = _mk_iw(node_pool=_PoisonPool(), inspector=_PoisonInspector())
    iw._get_self_inspector = lambda: _touches.append("get_self_inspector") or _PoisonInspector()
    _orig_legs = PSR.legs_learn_provider
    def _poison_legs(*a, **k):
        _touches.append("legs_learn_provider")
        raise AssertionError("default-off 不得读取 legs_learn_log")
    monkeypatch.setattr(PSR, "legs_learn_provider", _poison_legs)
    ctx = _ctx(question="你最近运行得怎么样", intent="元认知报告", cid="dlg:408:off")
    assert iw._m49408_handler_live_try(ctx) is None
    assert _touches == []
    assert iw._inference_count == 0 and iw._cache_calls == []
    # 默认关：request_core 仍走原 detector 桩
    res = iw._m456_request_core(ctx, {})
    assert res["status"] == "orig_chain"
    assert iw._detector_calls == ["你最近运行得怎么样"]
    assert _touches == []
    assert iw._inference_count == 0 and iw._cache_calls == [] and iw._emit_calls == []
    # 技术推理同样零读取
    iw2 = _mk_iw(node_pool=_PoisonPool(), inspector=_PoisonInspector())
    iw2._get_self_inspector = lambda: _touches.append("get_self_inspector") or _PoisonInspector()
    ctx2 = _ctx(question="这个函数报错怎么修", intent="技术推理",
                cid="dlg:408:off2", memory="报错见 a.py:1")
    assert iw2._m49408_handler_live_try(ctx2) is None
    assert _touches == []
    assert _orig_legs is not None


def test_tc4_gate_scope_pct_bucket_and_breaker(monkeypatch):
    ctx = _ctx(question="你最近运行得怎么样", intent="元认知报告", cid="dlg:408:gate")
    _touches = []
    class _PoisonInspector:
        def detect_code_issues(self, *a, **k):
            _touches.append("insp")
            return []
    iw = _mk_iw(node_pool=None, inspector=_PoisonInspector())
    _orig_legs = PSR.legs_learn_provider
    monkeypatch.setattr(PSR, "legs_learn_provider",
                        lambda *a, **k: _touches.append("legs") or [])

    # 开关开但 scope 不匹配
    with monkeypatch.context() as m:
        _enable_live(m, scope="code_reasoning", pct=100)
        assert iw._m49408_handler_live_try(ctx) is None
    # 开关开、scope 命中但 PCT=0
    monkeypatch.setattr(config, "ENABLE_M458_HANDLER_LIVE", True, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_SCOPE", "all", raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", 0, raising=False)
    assert iw._m49408_handler_live_try(ctx) is None
    # 分桶 ≥ PCT
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", 50, raising=False)
    monkeypatch.setattr(IW, "_m458_live_bucket", staticmethod(lambda cid, salt="m458": 50))
    assert iw._m49408_handler_live_try(ctx) is None
    assert _touches == []

    # 失败两次触发熔断，且失败不写 handled_by
    monkeypatch.setattr(IW, "_m458_live_bucket", staticmethod(lambda cid, salt="m458": 0))
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", 100, raising=False)
    monkeypatch.setattr(IW, "_M458_LIVE_WINDOW", [])
    monkeypatch.setattr(IW, "_M458_LIVE_TRIPPED", False)
    monkeypatch.setattr(IW, "_M458_LIVE_TRIP_REASON", "")
    stamps = []
    monkeypatch.setattr(TR, "stamp", lambda cid, **kw: stamps.append((cid, kw)))
    _calls = {"n": 0}
    def _boom_build(*a, **k):
        _calls["n"] += 1
        raise RuntimeError("builder boom")
    monkeypatch.setattr(PSR, "build_self_report_answer", _boom_build)
    iw_fail = _mk_iw(node_pool=None, inspector=object())
    assert iw_fail._m49408_handler_live_try(ctx) is None
    assert IW._M458_LIVE_TRIPPED is False
    assert stamps == [], "失败时不得写 handled_by/method stamp"
    assert iw_fail._m49408_handler_live_try(ctx) is None
    assert IW._M458_LIVE_TRIPPED is True
    assert _calls["n"] == 2
    assert stamps == [], "失败不得写 handled_by"
    # 熔断后即便 builder 恢复可用也拒执行
    monkeypatch.setattr(PSR, "build_self_report_answer", lambda *a, **k: "恢复答案")
    _touch_before_trip = len(_touches)
    assert iw_fail._m49408_handler_live_try(ctx) is None
    assert _calls["n"] == 2
    assert len(_touches) == _touch_before_trip, "熔断后不得再触发 provider 读取"
    # code_reasoning 失败（空答案）同样不写 handled_by 并计入失败窗口
    monkeypatch.setattr(IW, "_M458_LIVE_WINDOW", [])
    monkeypatch.setattr(IW, "_M458_LIVE_TRIPPED", False)
    monkeypatch.setattr(IW, "_M458_LIVE_TRIP_REASON", "")
    _enable_live(monkeypatch, scope="all", pct=100)
    monkeypatch.setattr(PSR, "build_code_reasoning_answer", lambda *a, **k: "")
    code_ctx = _ctx(question="这个函数报错怎么修", intent="技术推理",
                    cid="dlg:408:gatec", memory="报错见 a.py:1")
    assert iw._m49408_handler_live_try(code_ctx) is None
    assert stamps == []
    assert IW._M458_LIVE_WINDOW == [False]
    assert _orig_legs is not None


def test_tc4_mapping_old_external_methods_unchanged():
    assert DV.answer_source_of("inner_world", "self_report") == "local"
    assert DV.answer_source_of("inner_world", "code_reasoning") == "local"
    for _m in ("deep_think", "ALL", "self_awareness", "contemplation"):
        assert DV.answer_source_of("inner_world", _m) == "external_generation"
    assert DV.answer_source_of("inner_world", "no_such_method_408") is None
    assert "self_report" not in DV._EXTERNAL_INNER_METHODS
    assert {"self_report", "code_reasoning"} <= set(DV._LOCAL_INNER_METHODS)
