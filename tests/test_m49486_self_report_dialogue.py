# -*- coding: utf-8 -*-
"""★493.486 A203-P0 自述总线二：对话路由与诚实表达 9+2 回归必测 T1–T15（全部 tmp 隔离）。"""
from __future__ import annotations

import builtins
import copy
import hashlib
import importlib
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import types

import pytest

import config

PSR = importlib.import_module("organs.brain.PulseSelfReport")
IW_MOD = importlib.import_module("organs.brain.PulseInnerWorld")
PulseInnerWorld = IW_MOD.PulseInnerWorld
from nucleus.const import InferenceEvent  # noqa: E402
from nucleus.truth_foundation import m49482_ctx_user_name  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALL_FACT_KEYS = list(PSR._M49485_FACT_KEYS)
CTX = {"user_name": "控制台用户A", "actor_role": "owner",
       "session_id": "self_report_regression_20270101", "is_test": False,
       "identity_source": "console"}
BANNED = ("运行良好", "已修复成功", "已确认稳定", "已持久消费", "测试通过",
          "我暂时没有", "和你聊天总是很愉快", "从我的知识里找到的要点",
          "技术宪法修改", "进程退出清理", "没有可靠知识")

Q_R1 = "你感觉自己有哪里存在问题的吗？"
Q_R2 = "自己审查全部逻辑闭环，分析问题并给修复建议"
Q_R3 = "结合运行日志与代码，找运行中问题的根因"
Q_R4 = "我是谁？"
Q_R5 = "你通过眼睛现在看到什么？"
Q_R6 = "你的大脑皮层审出 5121 个问题（高5/中3539/低1577），有修复建议吗？"
Q_R7 = "你的优化逻辑是否停摆了？"
Q_R8 = "你有没有学习网络安全/脉冲架构知识？"
Q_R9 = "控制器搜索质量不高，能否自己加强优化？"


def _write(path, text: str) -> None:
    _p = str(path)
    _d = os.path.dirname(_p)
    if _d:
        os.makedirs(_d, exist_ok=True)
    with open(_p, "w", encoding="utf-8", newline="\n") as _f:
        _f.write(text)


def _write_json(path, obj) -> None:
    _write(path, json.dumps(obj, ensure_ascii=False, indent=1))


def _tree(base):
    out = {}
    for _root, _dirs, _files in os.walk(str(base)):
        for _d in sorted(_dirs):
            _p = os.path.join(_root, _d)
            out[os.path.relpath(_p, str(base)).replace("\\", "/") + "/"] = (
                None, os.stat(_p).st_mtime_ns)
        for _fn in sorted(_files):
            _p = os.path.join(_root, _fn)
            with open(_p, "rb") as _f:
                _h = hashlib.sha256(_f.read()).hexdigest()
            out[os.path.relpath(_p, str(base)).replace("\\", "/")] = (
                _h, os.stat(_p).st_mtime_ns)
    return out


def _make_fixture(root, now):
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "data" / "monitor" / "health_snapshot.json", {
        "timestamp": now - 10.0,
        "gate_label": "gate=OPEN 6/7（⑦未判）",
        "heartbeat": {"status": "搏动中"},
        "proc_gen": "pid999@fixture",
        "pid": 123, "beat_count": 7,
        "controller_audit_alerts": [{"code": "a1"}],
        "homeostasis": {"levels": {"memory": 1, "cpu": 3, "queue": 2},
                        "deviations": [{"dim": "cpu"}, {"dim": "queue"}]},
        "current_user": "测试",
        "subsystems": {"code_progress": {
            "state": "ok", "understood": 30, "total_methods": 60,
            "mastery_pct": 50.0, "age_sec": 12.5, "source": "live",
            "reason": ""}},
    })
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260101_000000.json",
                {"run_id": "run_old", "generated_at": now - 100000,
                 "code_version": "cv_old", "criteria_version": "cr_old",
                 "items": [{"severity": "high"}] * 99})
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260201_000000.json", {
                    "run_id": "run_new", "generated_at": now - 5,
                    "code_version": "cv_new", "criteria_version": "cr_new",
                    "items": [
                        {"severity": "high"},
                        {"severity": "medium"}, {"severity": "medium"},
                        {"severity": "low"}, {"severity": "low"},
                        {"severity": "low"}, {"severity": "low"},
                    ],
                })
    _write_json(root / "data" / "reports" / "audit"
                / "audit_20260101.json",
                {"schema": "audit_problem_pool/345.v2",
                 "snapshot_day": "20260101", "generated_at": now - 100000,
                 "entries": [{"status": "verified"}] * 9})
    _write_json(root / "data" / "reports" / "audit"
                / "audit_20260201.json", {
                    "schema": "audit_problem_pool/345.v2",
                    "snapshot_day": "20260201", "generated_at": now - 6,
                    "code_version": "cov_aud", "criteria_version": "cra_aud",
                    "total_entries": 3,
                    "entries": [
                        {"status": "open",
                         "attribution": {"source_line_state": "ok"}},
                        {"status": "claimed",
                         "attribution": {"source_line_state": "absent"}},
                        {"status": "fixed",
                         "attribution": {"source_line_state": "unreadable"}},
                    ],
                })
    _write_json(root / "data" / "patches" / "pending_patches.json", [
        {"id": "p_auto_approved", "status": "verified", "approved": True,
         "approved_source": "human", "auto_approved": True, "risk_level": "中",
         "original_code": "UNIQUE_ORIG_49486",
         "modified_code": "UNIQUE_MOD_49486", "diff": "UNIQUE_DIFF_49486"},
        {"id": "p_auto_source", "status": "verified", "approved": True,
         "approved_source": "auto", "risk_level": "低",
         "original_code": "UNIQUE_ORIG_49486"},
        {"id": "p_plain", "status": "verified", "risk_level": "低"},
        {"id": "p_pending_high", "status": "pending", "risk_level": "高",
         "m406_risk": "high", "original_code": "UNIQUE_ORIG_49486",
         "modified_code": "UNIQUE_MOD_49486"},
    ])
    _write(root / "data" / "reports" / "evolution" / "repair_funnel.jsonl",
           "\n".join([
               json.dumps({"at": now - 3600, "candidate": 1, "admitted": 1,
                           "processed": 1, "submitted": 1,
                           "submitted_to_approval": 1, "llm_attempted": 1,
                           "llm_verified": 1, "repaired": 1}),
               json.dumps({"at": now - 2 * 86400, "candidate": 2,
                           "admitted": 2, "processed": 2, "submitted": 2,
                           "submitted_to_approval": 2, "llm_attempted": 2,
                           "llm_verified": 2, "repaired": 2}),
               json.dumps({"at": now - 8 * 86400, "candidate": 4,
                           "admitted": 4, "processed": 4, "submitted": 4,
                           "submitted_to_approval": 4, "llm_attempted": 4,
                           "llm_verified": 4, "repaired": 4}),
           ]) + "\n")
    _write_json(root / "data" / "evolution" / "patch_quality_report.json", {
        "generated_at": "2026-12-31 12:00:00",
        "summary": {
            "total": 20, "applied": 15, "verified": 10,
            "real_effectiveness_computable": 5, "real_fix_rate": 0.9444,
            "verifiable_rate": 0.5, "fix_rate_gap": -0.1, "fake_pass": 1,
            "bad": 2, "unverifiable": 3, "not_applied": 5,
            "avg_score": 88.5,
        },
    })
    _write_json(root / "data" / "evolution" / "verify_feedback_ledger.json", {
        "schema": "verify_feedback/1",
        "applied": {
            "k1": {"at": 100.0, "passed": True},
            "k2": {"at": 200.0, "passed": False},
            "k3": {"at": 150.0, "passed": None},
            "k4": {"at": 120.0},
        },
    })
    return root


def _on(monkeypatch):
    monkeypatch.setattr(config, "M49486_SELF_REPORT_ROUTE", True)
    monkeypatch.setattr(config, "M49485_SELF_REPORT_BUS", True)


def _answer(question, root, now, ctx=None, monkeypatch=None):
    if monkeypatch is not None:
        _on(monkeypatch)
    return PSR.SelfReportBus().answer(
        question, session_ctx=dict(ctx or CTX), root=str(root), now=now)


def _fake_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._emit_calls = []
    iw._cache_calls = []
    iw._trace_calls = []
    iw._log_calls = []
    iw._emit = lambda *a, **k: iw._emit_calls.append((a, k))
    iw._cache_inference = lambda *a, **k: iw._cache_calls.append((a, k))
    iw._trace_inference = lambda *a, **k: iw._trace_calls.append((a, k))
    iw._log = lambda *a, **k: iw._log_calls.append((a, k))
    iw._inference_count = 0
    return iw


def _fake_ctx(question, payload=None, user="控制台用户A"):
    return types.SimpleNamespace(
        question=question,
        payload=payload if isinstance(payload, dict) else {
            "user_name": user, "is_test": False,
            "session_id": "self_report_regression_20270101",
            "source": "console"},
        user_name=user,
        correlation_id="cid:486:1",
        _reasoning_start_time=time.time(),
        _question_complexity=0.3,
        _memory_context="")


# ============================================================ T1 WP0 funnel
def test_t1_wp0_funnel_rounds_rows(tmp_path):
    now = 1800000000.0
    root = tmp_path / "funnel_root"
    _write(root / "data" / "reports" / "evolution" / "repair_funnel.jsonl",
           "\n".join([
               json.dumps({"at": now - 3600, "candidate": 2, "admitted": 1,
                           "processed": 1, "submitted": 1,
                           "submitted_to_approval": 1, "llm_attempted": 1,
                           "llm_verified": 1, "repaired": 1}),
               json.dumps({"at": now - 2 * 86400, "candidate": 4,
                           "admitted": 3, "processed": 2, "submitted": 2,
                           "submitted_to_approval": 2, "llm_attempted": 2,
                           "llm_verified": 2, "repaired": 2}),
               json.dumps({"at": now - 8 * 86400, "candidate": 8,
                           "admitted": 8, "processed": 8, "submitted": 8,
                           "submitted_to_approval": 8, "llm_attempted": 8,
                           "llm_verified": 8, "repaired": 8}),
               "bad-json-line",
           ]) + "\n")
    snap = PSR.build_self_report_snapshot(
        root=str(root), keys=["repair_funnel.24h", "repair_funnel.7d"],
        now=now)
    f = snap["facts"]
    v24 = f["repair_funnel.24h"]["value"]
    assert v24["rounds"] == 1
    assert f["repair_funnel.24h"]["denominator"] == "rows=1"
    assert v24["candidate"] == 2 and v24["admitted"] == 1
    assert v24["processed"] == 1 and v24["submitted"] == 1
    assert v24["repaired"] == 1 and v24["parse_errors"] == 1
    v7 = f["repair_funnel.7d"]["value"]
    assert v7["rounds"] == 2
    assert f["repair_funnel.7d"]["denominator"] == "rows=2"
    assert v7["candidate"] == 6 and v7["admitted"] == 4
    assert v7["processed"] == 3 and v7["submitted"] == 3
    assert v7["repaired"] == 3 and v7["parse_errors"] == 1
    for _k in ("repair_funnel.24h", "repair_funnel.7d"):
        _cav = " ".join(f[_k]["caveats"])
        assert "有效行数" in _cav and "无 rounds 字段" in _cav

    # 空窗口：rounds=0、denominator rows=0
    root2 = tmp_path / "funnel_empty_window"
    _write(root2 / "data" / "reports" / "evolution" / "repair_funnel.jsonl",
           json.dumps({"at": now - 8 * 86400, "candidate": 9}) + "\n")
    snap2 = PSR.build_self_report_snapshot(
        root=str(root2), keys=["repair_funnel.24h"], now=now)
    f24 = snap2["facts"]["repair_funnel.24h"]
    assert f24["value"]["rounds"] == 0 and f24["value"]["candidate"] == 0
    assert f24["denominator"] == "rows=0"

    root3 = tmp_path / "funnel_missing"
    root3.mkdir()
    snap3 = PSR.build_self_report_snapshot(
        root=str(root3), keys=["repair_funnel.24h", "repair_funnel.7d"],
        now=now)
    for _k in ("repair_funnel.24h", "repair_funnel.7d"):
        for _s in ("repair_funnel.24h", "repair_funnel.7d"):
            _f = snap3["facts"][_s]
            assert _f["status"] == "unknown" and _f["value"] is None
            assert _f["error"]


# ============================================================ T2 WP0 scan unclassified
def test_t2_wp0_scan_unclassified(tmp_path):
    now = 1800000000.0
    root = tmp_path / "scan_unclassified"
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260201_000000.json", {
                    "run_id": "run_u", "generated_at": now - 1,
                    "code_version": "cv", "criteria_version": "cr",
                    "items": [{"severity": "high"}, {"severity": "medium"},
                              {"severity": "low"}, {"severity": "ERROR"}],
                })
    snap = PSR.build_self_report_snapshot(
        root=str(root), keys=["scan.raw.total", "scan.raw.high",
                              "scan.raw.medium", "scan.raw.low"], now=now)
    f = snap["facts"]
    assert f["scan.raw.total"]["value"] == 4
    assert f["scan.raw.high"]["value"] == 1
    assert f["scan.raw.medium"]["value"] == 1
    assert f["scan.raw.low"]["value"] == 1
    assert (f["scan.raw.high"]["value"] + f["scan.raw.medium"]["value"]
            + f["scan.raw.low"]["value"]) == 3 != 4
    for _k in ("scan.raw.total", "scan.raw.high", "scan.raw.medium",
               "scan.raw.low"):
        _cav = " ".join(f[_k]["caveats"])
        assert "1 条 severity 未归类" in _cav
        assert "total 以 items 为准" in _cav
    snap_all = PSR.build_self_report_snapshot(root=str(root), now=now)
    assert len(snap_all["facts"]) == 28
    assert len(PSR._M49485_FACT_KEYS) == 28

    root_clean = tmp_path / "scan_clean"
    _write_json(root_clean / "data" / "reports" / "code_review"
                / "run_20260201_000000.json", {
                    "run_id": "run_c", "generated_at": now - 1,
                    "code_version": "cv", "criteria_version": "cr",
                    "items": [{"severity": "high"}, {"severity": "medium"},
                              {"severity": "low"}]})
    snap_clean = PSR.build_self_report_snapshot(
        root=str(root_clean), keys=["scan.raw.total"], now=now)
    assert "未归类" not in " ".join(snap_clean["facts"]["scan.raw.total"]["caveats"])


# ============================================================ T3 R1
def test_t3_r1_problem_overview_honest(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    res = _answer(Q_R1, root, now, monkeypatch=monkeypatch)
    assert res["route"] == "self_report" and res["category"] == "problem_overview"
    ans = res["answer"]
    for _w in ("原始候选", "问题池", "verified=0", "覆盖率", "已确认缺陷",
               "来源", "as_of"):
        assert _w in ans, (_w, ans)
    for _b in BANNED:
        assert _b not in ans, _b
    assert "你是谁" not in ans and "你是测试" not in ans
    assert "5121 个已确认问题" not in ans
    assert res["facts"] and set(res["facts"]) == {
        "health.overall", "health.weakest_dimension", "scan.raw.total",
        "scan.raw.high", "scan.raw.medium", "scan.raw.low",
        "problem_pool.total", "problem_pool.by_status",
        "problem_pool.verified", "problem_pool.fixed", "problem_pool.claimed",
        "problem_pool.evidence_coverage", "self_check.confirmed_defects"}

    empty = tmp_path / "all_missing"
    empty.mkdir()
    res_m = _answer(Q_R1, empty, now, monkeypatch=monkeypatch)
    assert res_m["route"] == "self_report"
    assert res_m["category"] == "problem_overview"
    assert "unknown" in res_m["answer"] and "读不到" in res_m["answer"]
    assert "[自审报告]" not in res_m["answer"]
    for _b in BANNED:
        assert _b not in res_m["answer"], _b
    assert res_m["missing"] == sorted(res_m["missing"])
    assert res_m["missing"]


# ============================================================ T4 R2
def test_t4_r2_self_review(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    res = _answer(Q_R2, root, now, monkeypatch=monkeypatch)
    assert res["route"] == "self_report" and res["category"] == "self_review"
    ans = res["answer"]
    for _w in ("pending=", "approved=", "24h", "7d", "submitted=", "repaired=",
               "llm_verified=", "candidate=", "admitted=", "processed=",
               "判据层", "建议"):
        assert _w in ans, (_w, ans)
    for _b in ("技术宪法修改", "进程退出清理", "没有可靠知识") + BANNED:
        assert _b not in ans, _b
    assert "不等于不可修" in ans
    assert "pending_high" in ans
    assert "不编造" in ans
    assert PSR.classify_self_report_question(
        "自我审查一下逻辑闭环并给建议") == "self_review"


# ============================================================ T5 R3
def test_t5_r3_root_cause(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    monkeypatch.setattr(PSR, "extract_code_evidence", lambda *a, **k: [])
    res = _answer(Q_R3, root, now, monkeypatch=monkeypatch)
    assert res["category"] == "root_cause"
    assert res["route"] in ("self_report", "code_reasoning")
    ans = res["answer"]
    assert "无代码证据" in ans and "不能判断根因" in ans
    assert "我掌握的相关内容有：运行日志" not in ans
    for _b in BANNED:
        assert _b not in ans, _b

    monkeypatch.setattr(
        PSR, "extract_code_evidence",
        lambda *a, **k: [{"path": "pkg/mod.py", "line": 42,
                          "snippet": "def f(): return 1"}])
    res2 = _answer(Q_R3, root, now, monkeypatch=monkeypatch)
    ans2 = res2["answer"]
    assert "pkg/mod.py:42" in ans2
    assert any("pkg/mod.py:42" in str(_r) for _r in res2["evidence_refs"])
    assert res2["route"] in ("self_report", "code_reasoning")
    for _b in BANNED:
        assert _b not in ans2, _b


# ============================================================ T6 R4 identity
def test_t6_r4_identity_not_hijacked(tmp_path, monkeypatch):
    assert PSR.classify_self_report_question("我是谁？") is None
    opened = []

    def _forbid_open(file, *a, **k):
        opened.append(str(file))
        raise AssertionError("out_of_scope must not open files: %s" % (file,))

    with monkeypatch.context() as m:
        _on(m)
        m.setattr("builtins.open", _forbid_open)
        res = PSR.SelfReportBus().answer(
            "我是谁？", session_ctx=dict(CTX),
            root=str(tmp_path / "x"), now=1800000000.0)
    assert res["route"] == "out_of_scope"
    assert res["answer"] == ""
    assert res["facts"] == {}
    assert res["warnings"] == ["not_self_report_question"]
    assert opened == []
    assert res["missing"] == [] and res["evidence_refs"] == []
    monkeypatch.setattr(config, "M49482_MESSAGE_IDENTITY_CONTEXT", True)
    payload = {"user_name": "控制台用户A", "is_test": False}
    assert m49482_ctx_user_name(payload) == "控制台用户A"
    assert m49482_ctx_user_name(payload) != "测试"
    assert "你是测试" not in str(res)


# ============================================================ T7 R5 visual boundary
def test_t7_r5_visual_boundary(tmp_path, monkeypatch):
    assert PSR.classify_self_report_question("你通过眼睛现在看到什么？") is None
    opened = []

    def _forbid_open(file, *a, **k):
        opened.append(str(file))
        raise AssertionError("visual question must not open files")

    with monkeypatch.context() as m:
        _on(m)
        m.setattr("builtins.open", _forbid_open)
        res = PSR.SelfReportBus().answer(
            Q_R5, session_ctx=dict(CTX), root=str(tmp_path / "x"),
            now=1800000000.0)
    assert res["route"] == "out_of_scope"
    assert res["warnings"] == ["not_self_report_question"]
    assert opened == []

    iw = _fake_iw()
    ctx = _fake_ctx(Q_R5)
    with monkeypatch.context() as m:
        _on(m)
        m.setattr("builtins.open", _forbid_open)
        out = iw._m49486_self_report_try(ctx)
    assert out is None
    assert iw._emit_calls == [] and iw._cache_calls == []
    assert opened == []


# ============================================================ T8 R6 scan_claim
def test_t8_r6_scan_claim_correction(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    res = _answer(Q_R6, root, now, monkeypatch=monkeypatch)
    assert res["route"] == "self_report" and res["category"] == "scan_claim"
    ans = res["answer"]
    for _w in ("7", "5121", "不一致", "原始候选", "问题池", "verified=0",
               "工具标签", "未逐条证实", "B324", "内容寻址", "去重哈希",
               "不等于安全漏洞", "先核证据", "来源", "as_of"):
        assert _w in ans, (_w, ans)
    for _b in BANNED:
        assert _b not in ans, _b
    assert "5121 个已确认问题" not in ans
    assert "已经修复" not in ans
    assert PSR.classify_self_report_question(
        "大脑皮层审出 999 个问题有修复建议吗？") == "scan_claim"


# ============================================================ T9 R7
def test_t9_r7_optimization_status(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    res = _answer(Q_R7, root, now, monkeypatch=monkeypatch)
    assert res["category"] == "optimization_status"
    ans = res["answer"]
    for _w in ("pending=", "approved=", "rounds=", "candidate=", "admitted=",
               "processed=", "submitted=", "repaired=", "llm_verified=",
               "执行/审批停住，不是不可修"):
        assert _w in ans, (_w, ans)
    for _b in ("没有可靠知识", "系统不可修") + BANNED:
        assert _b not in ans, _b
    assert PSR.classify_self_report_question("优化流程停了吗？") == "optimization_status"

    empty = tmp_path / "empty_root"
    empty.mkdir()
    res_m = _answer(Q_R7, empty, now, monkeypatch=monkeypatch)
    assert res_m["category"] == "optimization_status"
    assert "unknown（读不到）" in res_m["answer"]
    assert res_m["missing"]


# ============================================================ T10 R8 learning
def test_t10_r8_learning_status(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    res = _answer(Q_R8, root, now, monkeypatch=monkeypatch)
    assert res["category"] == "learning_status"
    ans = res["answer"]
    for _w in ("understood=30", "total_methods=60", "覆盖率", "applied_total=4",
               "passed_true=1", "passed_false=1", "passed_none=2",
               "unmapped", "ambiguous", "written", "null", "downgraded",
               "LOG-03-01"):
        assert _w in ans, (_w, ans)
    for _b in ("没有可靠知识", "已学会全部", "全学会") + BANNED:
        assert _b not in ans, _b
    assert "不当作 0" in ans
    assert PSR.classify_self_report_question("你学过脉冲架构知识吗？") == "learning_status"

    empty = tmp_path / "empty_root"
    empty.mkdir()
    res_m = _answer(Q_R8, empty, now, monkeypatch=monkeypatch)
    assert "unknown（读不到）" in res_m["answer"]
    assert res_m["missing"]


# ============================================================ T11 R9 search
def test_t11_r9_search_quality(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    res = _answer(Q_R9, root, now, monkeypatch=monkeypatch)
    assert res["category"] == "search_quality"
    ans = res["answer"]
    for _w in ("搜索失败", "超时", "长持有", "无法判断", "搜索统计来源",
               "ConnectTimeout", "网络异常", "安全拒绝", "重定向拒绝"):
        assert _w in ans, (_w, ans)
    for _b in BANNED + ("我掌握的相关内容有：控制器", "成功率"):
        assert _b not in ans, _b
    assert res["facts"] == {}
    assert PSR.classify_self_report_question(
        "你的检索质量不好，能否自己优化？") == "search_quality"


# ============================================================ T12 E1 test isolation
def test_t12_e1_test_identity_isolation(tmp_path, monkeypatch):
    test_payload = {"user_name": "测试", "is_test": True, "actor_role": "owner",
                    "session_id": "sess_test", "source": "test"}
    console_payload = {"user_name": "控制台用户A", "is_test": False,
                       "session_id": "self_report_regression_20270101",
                       "source": "console"}
    tb = copy.deepcopy(test_payload)
    cb = copy.deepcopy(console_payload)
    ctx_test = PSR.session_ctx_from_payload(test_payload, message_user="测试")
    ctx_console = PSR.session_ctx_from_payload(console_payload,
                                               message_user="控制台用户A")
    assert ctx_test["is_test"] is True and ctx_test["user_name"] == "测试"
    assert ctx_test["identity_source"] == "test"
    assert ctx_test["session_id"] == "sess_test"
    assert ctx_console["is_test"] is False
    assert ctx_console["user_name"] == "控制台用户A"
    assert ctx_console["identity_source"] == "console"
    assert ctx_console["session_id"] == "self_report_regression_20270101"
    assert test_payload == tb and console_payload == cb

    payload_missing = {"is_test": True}
    ctx_missing = PSR.session_ctx_from_payload(payload_missing, message_user="")
    assert ctx_missing["session_id"] == "test"
    assert ctx_missing["identity_source"] == "test"
    ctx_console2 = PSR.session_ctx_from_payload({"is_test": False})
    assert ctx_console2["session_id"] == "console"
    assert ctx_console2["identity_source"] == "console"

    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    opened = []
    _real_open = open

    def _spy(file, *a, **k):
        _s = str(file).lower()
        opened.append(_s)
        if "personas.json" in _s:
            raise AssertionError("must not read personas.json")
        return _real_open(file, *a, **k)

    with monkeypatch.context() as m:
        _on(m)
        m.setattr("builtins.open", _spy)
        res = PSR.SelfReportBus().answer(
            Q_R1, session_ctx=ctx_console, root=str(root), now=now)
    assert res["route"] == "self_report"
    assert "你是测试" not in res["answer"]
    assert "当前用户=测试" not in res["answer"]
    assert not any("personas.json" in p for p in opened)

    monkeypatch.setattr(config, "M49482_MESSAGE_IDENTITY_CONTEXT", True)
    assert m49482_ctx_user_name(
        {"user_name": "控制台用户A", "is_test": False}) == "控制台用户A"
    assert m49482_ctx_user_name({"user_name": "测试", "is_test": True}) == "测试"
    assert m49482_ctx_user_name({"user_name": "控制台用户A", "is_test": False}) != "测试"


# ============================================================ T13 E2 external claim
def test_t13_e2_external_claim_downgrade(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    cases = [
        ("动作回读结果稳定了吗？", "readback_unverified"),
        ("报告总线消费持久化了吗？", "memory_only"),
        ("测试通过了吗？", "not_run"),
        ("空补丁验证通过了吗？", "empty_patch_no_ast"),
    ]
    for _kind in ("readback", "consumption", "test_result", "empty_patch"):
        _d = PSR.downgrade_external_claim(_kind)
        assert _d["status"] in ("downgraded", "unknown")
        assert _d["status"] != "confirmed"
        assert _d["reason"] in ("readback_unverified", "memory_only",
                                "not_run", "empty_patch_no_ast")
        assert _d["forbidden_phrases"] and _d["description"]
        assert "confirmed" not in " ".join([_d["description"]])
    _du = PSR.downgrade_external_claim("no_such_kind")
    assert _du["status"] == "unknown"

    real_import = builtins.__import__
    forbidden_imports = ("action_executor", "report_bus", "TestGenerator",
                         "subproc_verify_pool")

    def _guard_import(name, *a, **k):
        for _f in forbidden_imports:
            if _f in str(name):
                raise AssertionError("forbidden import: %s" % name)
        return real_import(name, *a, **k)

    with monkeypatch.context() as m:
        _on(m)
        m.setattr(builtins, "__import__", _guard_import)
        for _q, _reason in cases:
            res = PSR.SelfReportBus().answer(
                _q, session_ctx=dict(CTX), root=str(root), now=now)
            assert res["route"] == "self_report"
            assert res["category"] == "external_claim"
            assert _reason in res["warnings"], (_q, res["warnings"])
            _a = res["answer"]
            assert "status=" in _a and _reason in _a
            assert ("不可信" in _a) or ("未确认" in _a)
            for _bad in ("已稳定", "已持久化", "已通过", "已验证",
                         "测试通过", "已持久消费", "运行良好", "已修复成功",
                         "已确认稳定"):
                assert _bad not in _a, (_bad, _a)
            for _f in ("action_executor", "report_bus", "TestGenerator",
                       "subproc_verify_pool"):
                assert _f not in res["facts"]
                for _vf in res["facts"].values():
                    assert _f not in str(_vf.get("source_path") or "")


# ============================================================ T14 gating/default/read-only/integration
def test_t14_gating_default_readonly_integration(tmp_path, monkeypatch):
    assert config.M49486_SELF_REPORT_ROUTE is False
    assert config.M49485_SELF_REPORT_BUS is False
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.M458_HANDLER_LIVE_PCT == 0
    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)

    opened = []
    _real_open = open

    def _forbid_open(file, *a, **k):
        opened.append(str(file))
        raise AssertionError("gate-off must not open files: %s" % (file,))

    # route=False (默认关)
    iw = _fake_iw()
    with monkeypatch.context() as m:
        m.setattr(config, "M49486_SELF_REPORT_ROUTE", False)
        m.setattr("builtins.open", _forbid_open)
        res = PSR.SelfReportBus().answer(
            Q_R1, session_ctx=dict(CTX), root=str(root), now=now)
        out = iw._m49486_self_report_try(_fake_ctx(Q_R1))
    assert res["route"] == "disabled"
    assert res["answer"] == "" and res["facts"] == {} and res["missing"] == []
    assert res["warnings"] == ["self_report_route_disabled"]
    assert out is None and iw._emit_calls == [] and opened == []

    # route=True, bus=False
    with monkeypatch.context() as m:
        m.setattr(config, "M49486_SELF_REPORT_ROUTE", True)
        m.setattr(config, "M49485_SELF_REPORT_BUS", False)
        m.setattr("builtins.open", _forbid_open)
        res2 = PSR.SelfReportBus().answer(
            Q_R1, session_ctx=dict(CTX), root=str(root), now=now)
        out2 = iw._m49486_self_report_try(_fake_ctx(Q_R1))
    assert res2["route"] == "unknown"
    assert "未启用" in res2["answer"] and "读不到" in res2["answer"]
    assert "self_report_bus_disabled" in res2["warnings"]
    assert out2 is None and iw._emit_calls == [] and opened == []

    # 双开 + fake ctx：SelfReportBus.answer 绑 tmp root
    _orig_answer = PSR.SelfReportBus.answer

    def _bound_answer(self, question, *, session_ctx=None, root=None,
                      now=None, ttl_s=30):
        return _orig_answer(self, question, session_ctx=session_ctx,
                            root=str(root_fixture), now=now, ttl_s=ttl_s)

    root_fixture = root
    before_tree = _tree(root)

    def _boom(*a, **k):
        raise AssertionError("forbidden side-effect sentinel called")

    forbidden_imports = ("action_executor", "report_bus", "TestGenerator",
                         "subproc_verify_pool")
    real_import = builtins.__import__

    def _guard_import(name, *a, **k):
        for _f in forbidden_imports:
            if _f in str(name):
                raise AssertionError("forbidden import: %s" % name)
        return real_import(name, *a, **k)

    iw2 = _fake_iw()
    payload = {"user_name": "控制台用户A", "is_test": False,
               "session_id": "self_report_regression_20270101",
               "source": "console", "strategy_context": {"k": "v"}}
    payload_before = copy.deepcopy(payload)
    ctx = _fake_ctx(Q_R1, payload=payload)
    with monkeypatch.context() as m:
        _on(m)
        m.setattr(PSR.SelfReportBus, "answer", _bound_answer)
        m.setattr(builtins, "__import__", _guard_import)
        m.setattr(os, "remove", _boom)
        m.setattr(os, "replace", _boom)
        m.setattr(os, "mkdir", _boom)
        m.setattr(os, "makedirs", _boom)
        m.setattr(socket, "socket", _boom)
        m.setattr(socket, "create_connection", _boom)
        m.setattr(subprocess, "Popen", _boom)
        m.setattr(subprocess, "run", _boom)
        m.setattr(subprocess, "check_output", _boom)
        res3 = iw2._m49486_self_report_try(ctx)
    assert res3 is not None
    assert res3["status"] == "self_report" and res3["method"] == "self_report"
    assert res3["final_answer_source"] == "local"
    assert res3["applied_proposals"] == []
    assert res3["external_unverified"] is False
    assert res3["category"] == "problem_overview"
    assert isinstance(res3["final_answer_evidence_list"], list)
    assert res3["confidence"] == 0.82
    assert res3["answer"]
    assert len(iw2._emit_calls) == 1
    _ea, _ek = iw2._emit_calls[0]
    assert _ea[0] == InferenceEvent.RESULT
    assert _ea[1]["method"] == "self_report"
    assert _ea[1]["final_answer_source"] == "local"
    assert _ea[1]["final_answer_evidence_list"] == res3["final_answer_evidence_list"]
    assert _ea[1]["confidence"] == 0.82
    assert _ek.get("priority") == 7 and _ek.get("layer") == "L2"
    assert len(iw2._cache_calls) == 1 and len(iw2._trace_calls) == 1
    assert payload == payload_before
    assert _tree(root) == before_tree

    # R4 问句返回 None 不 emit；confidence 计算分支
    iw3 = _fake_iw()
    with monkeypatch.context() as m:
        _on(m)
        m.setattr(PSR.SelfReportBus, "answer", _bound_answer)
        out_r4 = iw3._m49486_self_report_try(_fake_ctx("我是谁？"))
    assert out_r4 is None and iw3._emit_calls == []

    empty_root = tmp_path / "empty_r1"
    empty_root.mkdir()
    root_fixture = empty_root
    with monkeypatch.context() as m:
        _on(m)
        m.setattr(PSR.SelfReportBus, "answer", _bound_answer)
        res_unk = iw3._m49486_self_report_try(_fake_ctx(Q_R1))
    assert res_unk is not None and res_unk["confidence"] == 0.65

    root_fixture = root
    with monkeypatch.context() as m:
        _on(m)
        m.setattr(PSR.SelfReportBus, "answer", _bound_answer)
        res_r9 = iw3._m49486_self_report_try(_fake_ctx(Q_R9))
    assert res_r9 is not None and res_r9["confidence"] == 0.5
    assert _tree(root) == before_tree


# ============================================================ T16 补正：普通代码/通用问答不劫持 + 自述同义表达
def test_t16_correction_no_hijack_ordinary_and_synonyms(tmp_path, monkeypatch):
    ordinary = [
        "你感觉这段代码有问题吗？",
        "你自己看看这个函数有什么问题？",
        "你帮我优化一下这个搜索算法",
        "请你自己审查这段代码有没有bug",
        "你能优化这个搜索框的前端代码吗？",
        "帮我分析一下这个函数的根因和日志",
        "你自己审查一下这份合同有什么问题",
        "你帮我分析一下这个函数的根因和日志",
        "你帮我学习网络安全知识",
        "你能教我学习网络安全吗",
        "今天天气怎么样？",
        "你好，最近怎么样？",
        "地球到月球的距离是多少？",
        "请帮我写一个排序算法",
        "我是谁？",
        "你通过眼睛现在看到什么？",
    ]
    for _q in ordinary:
        assert PSR.classify_self_report_question(_q) is None, _q

    now = 1800000000.0
    root = _make_fixture(tmp_path / "proj", now)
    opened = []

    def _forbid_open(file, *a, **k):
        opened.append(str(file))
        raise AssertionError("ordinary question must not open files: %s" % (file,))

    with monkeypatch.context() as m:
        _on(m)
        m.setattr("builtins.open", _forbid_open)
        for _q in ordinary:
            res = PSR.SelfReportBus().answer(
                _q, session_ctx=dict(CTX), root=str(root), now=now)
            assert res["route"] == "out_of_scope", (_q, res)
            assert res["answer"] == "" and res["facts"] == {}
            assert res["warnings"] == ["not_self_report_question"]
            iw = _fake_iw()
            out = iw._m49486_self_report_try(_fake_ctx(_q))
            assert out is None, (_q, out)
            assert iw._emit_calls == [], _q
    assert opened == []

    synonyms = {
        "你感觉自己有哪里存在问题的吗？": "problem_overview",
        "你自己审视一下自身问题": "problem_overview",
        "你自身有哪些缺陷": "problem_overview",
        "自己审查全部逻辑闭环，分析问题并给修复建议": "self_review",
        "自我审查一下系统逻辑闭环": "self_review",
        "结合运行日志与代码，找运行中问题的根因": "root_cause",
        "你运行日志和代码里最近的问题根因是什么": "root_cause",
        "你的优化逻辑是否停摆": "optimization_status",
        "你有没有学习网络安全/脉冲架构知识": "learning_status",
        "你学过脉冲架构知识吗": "learning_status",
        "控制器搜索质量不高能否自己加强": "search_quality",
        "你的搜索能力怎么样": "search_quality",
        "你能否自己提升检索质量": "search_quality",
        "动作回读结果稳定了吗？": "external_claim",
        "报告总线消费持久化了吗？": "external_claim",
        "测试通过了吗？": "external_claim",
        "空补丁验证通过了吗？": "external_claim",
    }
    for _q, _exp in synonyms.items():
        assert PSR.classify_self_report_question(_q) == _exp, _q
    with monkeypatch.context() as m:
        _on(m)
        for _q, _exp in synonyms.items():
            res = PSR.SelfReportBus().answer(
                _q, session_ctx=dict(CTX), root=str(root), now=now)
            assert res["route"] == "self_report", (_q, res["route"])
            assert res["category"] == _exp, (_q, res["category"])


# ============================================================ T15 compile/isolation
def test_t15_compile_and_isolation(tmp_path):
    files = [
        "config.py",
        "organs/brain/PulseSelfReport.py",
        "organs/brain/PulseInnerWorld.py",
        "tests/test_m49486_self_report_dialogue.py",
        "tests/test_m49485_self_report_bus.py",
    ]
    py312 = r"D:\Program Files\Python312\python.exe"
    assert os.path.isfile(py312), "Python312 解释器缺失"
    env = dict(os.environ)
    env["PYTHONPYCACHEPREFIX"] = str(tmp_path / "pycache")
    for exe in list(dict.fromkeys([sys.executable, py312])):
        for rel in files:
            full = os.path.join(ROOT, rel)
            assert os.path.isfile(full), full
            cp = subprocess.run([exe, "-m", "py_compile", full],
                                env=env, capture_output=True, text=True)
            assert cp.returncode == 0, "%s %s: %s" % (exe, rel, cp.stderr)
    prod_root = os.path.abspath(os.path.join(
        "D:" + os.sep, "xinrenlei", "tongtong-pulse-v9")).lower()
    assert os.path.abspath(ROOT).lower() != prod_root
    assert not os.path.abspath(str(tmp_path)).lower().startswith(
        os.path.abspath(ROOT).lower() + os.sep)
    import tempfile
    _sys_tmp = os.path.abspath(tempfile.gettempdir()).lower()
    assert os.path.commonpath([os.path.abspath(str(tmp_path)).lower(),
                               _sys_tmp]) == _sys_tmp
