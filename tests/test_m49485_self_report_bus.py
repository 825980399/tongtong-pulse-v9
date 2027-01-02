# -*- coding: utf-8 -*-
"""★493.485 A203-P0 自述总线一（只读事实层）必测 T1–T15（全部 tmp 隔离，不碰生产 data/logs）。"""
from __future__ import annotations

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

import pytest

import config

PSR = importlib.import_module("organs.brain.PulseSelfReport")
CLI_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tools", "m49485_self_report_snapshot.py")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FACT_KEYS_13 = {
    "value", "unit", "status", "confidence", "source", "source_path",
    "source_ts", "as_of", "denominator", "coverage", "caveats",
    "evidence_ref", "error",
}
SRC_KEYS_7 = {"name", "path", "kind", "read_at", "source_ts",
              "sha256", "readonly"}
ALL_FACT_KEYS = list(PSR._M49485_FACT_KEYS)
BANNED_WORDS = ("运行良好", "已修复成功", "已确认稳定", "已持久消费", "测试通过")
CTX = {"user_name": "控制台用户A", "actor_role": "owner",
       "session_id": "self_report_regression_20270101", "is_test": True,
       "identity_source": "console"}


def _write(path, text: str) -> None:
    _p = str(path)
    _d = os.path.dirname(_p)
    if _d:
        os.makedirs(_d, exist_ok=True)
    with open(_p, "w", encoding="utf-8", newline="\n") as _f:
        _f.write(text)


def _write_json(path, obj) -> None:
    _write(path, json.dumps(obj, ensure_ascii=False, indent=1))


def _read_json(path):
    with open(str(path), encoding="utf-8") as _f:
        return json.load(_f)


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


def _health_obj(now, ts_delta=-10.0, current_user="测试"):
    return {
        "timestamp": now + ts_delta,
        "gate_label": "gate=OPEN 6/7（⑦未判）",
        "heartbeat": {"status": "搏动中"},
        "proc_gen": "pid999@fixture",
        "pid": 123,
        "beat_count": 7,
        "controller_audit_alerts": [{"code": "a1"}],
        "homeostasis": {
            "levels": {"memory": 1, "cpu": 3, "queue": 2},
            "deviations": [{"dim": "cpu"}, {"dim": "queue"}],
        },
        "current_user": current_user,
        "subsystems": {
            "code_progress": {
                "state": "ok", "understood": 30, "total_methods": 60,
                "mastery_pct": 50.0, "age_sec": 12.5, "source": "live",
                "reason": "",
            },
        },
    }


def _make_full_fixture(root, now):
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "data" / "monitor" / "health_snapshot.json",
                _health_obj(now))
    old_run = {"run_id": "run_old", "generated_at": now - 100000,
               "code_version": "cv_old", "criteria_version": "cr_old",
               "items": [{"severity": "high"}] * 10}
    new_run = {
        "run_id": "run_new", "generated_at": now - 5,
        "code_version": "cv_new", "criteria_version": "cr_new",
        "items": [
            {"severity": "high"}, {"severity": "HIGH"},
            {"severity": "medium"}, {"severity": "low"},
            {"severity": "warning"}, {"severity": "bogus"},
        ],
    }
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260101_000000.json", old_run)
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260201_000000.json", new_run)
    old_audit = {"schema": "audit_problem_pool/345.v2",
                 "snapshot_day": "20260101", "generated_at": now - 100000,
                 "entries": [{"status": "verified"}] * 10}
    new_audit = {
        "schema": "audit_problem_pool/345.v2", "snapshot_day": "20260201",
        "generated_at": now - 6, "code_version": "cov_aud",
        "criteria_version": "cra_aud", "total_entries": 4,
        "entries": [
            {"status": "open",
             "attribution": {"source_line_state": "ok"}},
            {"status": "claimed",
             "attribution": {"source_line_state": "absent"}},
            {"status": "fixed",
             "attribution": {"source_line_state": "unreadable"}},
            {"status": "open", "attribution": {}},
        ],
    }
    _write_json(root / "data" / "reports" / "audit"
                / "audit_20260101.json", old_audit)
    _write_json(root / "data" / "reports" / "audit"
                / "audit_20260201.json", new_audit)
    _write_json(root / "data" / "patches" / "pending_patches.json", [
        {"id": "p_auto", "status": "verified", "approved": True,
         "approved_source": "human", "auto_approved": True,
         "risk_level": "中", "original_code": "UNIQUE_ORIG_49485",
         "modified_code": "UNIQUE_MOD_49485", "diff": "UNIQUE_DIFF_49485"},
        {"id": "p_human", "status": "verified", "approved": True,
         "approved_source": "human", "risk_level": "低",
         "original_code": "UNIQUE_ORIG_49485",
         "modified_code": "UNIQUE_MOD_49485"},
        {"id": "p_plain", "status": "verified", "risk_level": "低"},
        {"id": "p_pending_high", "status": "pending", "risk_level": "高",
         "m406_risk": "high", "original_code": "UNIQUE_ORIG_49485",
         "modified_code": "UNIQUE_MOD_49485", "diff": "UNIQUE_DIFF_49485"},
    ])
    _write(root / "data" / "reports" / "evolution" / "repair_funnel.jsonl",
           "\n".join([
               json.dumps({"at": now - 3600, "rounds": 1, "candidate": 2,
                           "admitted": 1, "processed": 1, "submitted": 1,
                           "submitted_to_approval": 1, "llm_attempted": 1,
                           "llm_verified": 1, "repaired": 1}),
               json.dumps({"at": now - 2 * 86400, "rounds": 2,
                           "candidate": 4, "admitted": 3, "processed": 2,
                           "submitted": 2, "submitted_to_approval": 2,
                           "llm_attempted": 2, "llm_verified": 2,
                           "repaired": 2}),
               json.dumps({"at": now - 8 * 86400, "rounds": 4,
                           "candidate": 8, "admitted": 8, "processed": 8,
                           "submitted": 8, "submitted_to_approval": 8,
                           "llm_attempted": 8, "llm_verified": 8,
                           "repaired": 8}),
               json.dumps({"at": now + 100, "rounds": 100, "candidate": 100}),
               "not-json-bad-line",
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


def _make_health_root(root, now, ts_delta=10.0, current_user="测试"):
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "data" / "monitor" / "health_snapshot.json",
                _health_obj(now, ts_delta=ts_delta, current_user=current_user))
    return root


def _make_audit_root(root, now, audit_obj):
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "data" / "reports" / "audit"
                / "audit_20260201.json", audit_obj)
    return root


# ============================================================ T1 配置默认
def test_t1_config_defaults():
    assert config.M49485_SELF_REPORT_BUS is False
    assert config.M49478_D13_SHADOW is True
    for _n in ("M49478_CLARIFY_FOLLOWUP_GUARD", "M49478_CONCEPT_FRAGMENT_GUARD",
               "M49478_SELF_STATUS_REAL", "M49478_VERSION_HEAD_DIRECT"):
        assert getattr(config, _n) is False, _n
    for _n in ("M49480_PASS2_MODULE_SIG", "M49480_CALL_GRAPH_SINGLE_FLIGHT",
               "M49480_STRUCT_CHANGE_DIRTY_ONLY", "M49480_CACHE_BYTES_OBSERVE",
               "M49480_DUMP_HEALTH_SPLIT_OBSERVE", "M49480_SAMPLES_COMPACT"):
        assert getattr(config, _n) is False, _n
    assert config.M49480_CALL_GRAPH_RESULT_TTL_SEC == 0
    for _n in ("M49482_TEST_PRESENCE_ISOLATED", "M49482_PRESENCE_SCOPE_GUARD",
               "M49482_MESSAGE_IDENTITY_CONTEXT", "M49482_ANTI_GREEN",
               "M49482_RFL_LOG_TOPRATE", "M49482_POOL_EVIDENCE_HASH",
               "M49482_POOL_COUNTS_LEDGER", "M49482_CANDIDATE_REJUDGE",
               "M49482_L2A_DICT_AUTOREFRESH"):
        assert getattr(config, _n) is False, _n
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.M458_HANDLER_LIVE_PCT == 0
    assert config.ENABLE_AUDIT_POOL_PERSIST is True


# ============================================================ T2 开关关
def test_t2_switch_off_no_read_and_old_behavior(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "M49485_SELF_REPORT_BUS", False)
    root = tmp_path / "off_root"
    (root / "data" / "monitor").mkdir(parents=True)
    _write(root / "data" / "monitor" / "health_snapshot.json", "{corrupt-sentinel")

    opened = []

    def _forbid_open(file, *a, **k):
        opened.append(str(file))
        raise AssertionError("switch off must not open any file: %s" % (file,))

    bus = PSR.SelfReportBus()
    with monkeypatch.context() as m:
        m.setattr("builtins.open", _forbid_open)
        snap = bus.snapshot(root=str(root), keys=["health.overall", "scan.raw.total"],
                            now=1800000000.0)
        fact = bus.get_fact("health.overall", root=str(root), now=1800000000.0)
    assert opened == []
    assert snap["schema_version"] == "self_report/1"
    assert snap["facts"] == {} and snap["sources"] == []
    assert "self_report_bus_disabled" in snap["warnings"]
    assert snap["missing"] == ["health.overall", "scan.raw.total"]
    assert bus.snapshot(root=str(root), now=1800000000.0)["missing"] == []
    assert set(fact.keys()) == FACT_KEYS_13
    assert fact["value"] is None and fact["status"] == "unknown"
    assert fact["confidence"] == "none" and fact["error"] == "disabled"

    plan = {"steps": [
        {"capability_id": "legs_learn_log",
         "evidence": [{"summary": "学习A", "path": "p1"}]},
        {"capability_id": "code_learning_stats",
         "evidence": [{"summary": "代码B", "path": "p2"}]},
        {"capability_id": "self_awareness",
         "evidence": [{"path": "x.py:1", "summary": "d",
                       "payload": {"severity": "P0", "issue_type": "other",
                                   "description": "d"}}]},
    ], "truthful_gaps": ["g1"]}
    expected = "\n".join([
        "[自审报告]", "一、最近学习情况（最近7天）",
        "- 双腿学习日志（legs_learn_log）：共 1 条", "  1. 学习A（p1）",
        "- 代码学习节点（code_learning_stats）：共 1 条", "  1. 代码B（p2）",
        "二、推理/代码自审缺陷（SelfInspector medium+）",
        "- x.py:1 [P0] other: d", "证据缺口：g1"])
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        ans = PSR.build_self_report_answer("q", plan, days=7)
        ce = PSR.extract_code_evidence("请查 a.py:12", "", limit=3)
        ra = PSR.build_code_reasoning_answer(
            "q", [{"path": "a.py", "line": 3, "snippet": "s"}],
            code_evidence_count=1)
        ra_honest = PSR.build_code_reasoning_answer("q", [], code_evidence_count=0)
    assert ans == expected
    assert len(ce) == 1 and ce[0]["path"] == "a.py" and ce[0]["line"] == 12
    assert ra == ("[代码推理·本地证据]\n1. a.py:3 — s\n仅基于以上本地代码证据整理，未调用外部模型。")
    assert ra_honest == "该问题缺少代码上下文，我无法做代码类推理。"
    assert not [r for r in caplog.records
                if r.name.endswith("PulseSelfReport") and r.levelno >= logging.INFO]


# ============================================================ T3 快照 schema
def test_t3_snapshot_schema(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_full_fixture(tmp_path / "proj", now)
    monkeypatch.setattr(config, "BOOT_HEAD", "")
    snap = PSR.build_self_report_snapshot(
        root=str(root), session_ctx=dict(CTX), keys=None, ttl_s=30, now=now)
    assert set(snap.keys()) == {
        "schema_version", "generated_at", "as_of", "proc_gen",
        "startup_head", "sources", "facts", "missing", "warnings"}
    assert snap["schema_version"] == "self_report/1"
    time.strptime(snap["generated_at"], "%Y-%m-%dT%H:%M:%S")
    time.strptime(snap["as_of"], "%Y-%m-%dT%H:%M:%S")
    assert snap["proc_gen"] == "pid999@fixture"
    assert snap["startup_head"] == "unknown"
    assert set(snap["facts"].keys()) == set(ALL_FACT_KEYS)
    assert len(snap["facts"]) == 28
    for _k, _f in snap["facts"].items():
        assert set(_f.keys()) == FACT_KEYS_13, _k
        assert _f["status"] in PSR._M49485_STATUSES, _k
        assert _f["confidence"] in PSR._M49485_CONFIDENCES, _k
    assert snap["sources"], "有效 fixture 应有 SourceRef"
    for _s in snap["sources"]:
        assert set(_s.keys()) == SRC_KEYS_7
        assert _s["readonly"] is True
        assert re.fullmatch(r"[0-9a-f]{64}", _s["sha256"])
        assert isinstance(_s["read_at"], str) and _s["read_at"]
    assert snap["missing"] == []
    assert snap["missing"] == sorted([
        _k for _k, _f in snap["facts"].items() if _f["status"] == "unknown"])

    monkeypatch.setattr(config, "BOOT_HEAD", "abc123boot")
    snap2 = PSR.build_self_report_snapshot(
        root=str(root), session_ctx=dict(CTX), keys=["health.overall"], now=now)
    assert snap2["startup_head"] == "abc123boot"
    assert set(snap2["facts"].keys()) == {"health.overall"}

    snap3 = PSR.build_self_report_snapshot(
        root=str(root), session_ctx=dict(CTX),
        keys=["no.such.key", "health.overall"], now=now)
    assert snap3["facts"]["no.such.key"]["error"] == "unknown_fact_key"
    assert snap3["facts"]["no.such.key"]["value"] is None
    assert snap3["missing"] == ["no.such.key"]


# ============================================================ T4 health + stale
def test_t4_health_and_stale(tmp_path):
    now = 1800000000.0
    root = _make_health_root(tmp_path / "fresh", now, ts_delta=-10.0)
    snap = PSR.build_self_report_snapshot(
        root=str(root), keys=["health.overall", "health.weakest_dimension",
                              "health.issues_count"], ttl_s=30, now=now)
    f = snap["facts"]
    assert f["health.overall"]["value"] == "gate=OPEN 6/7（⑦未判）"
    assert f["health.overall"]["status"] == "derived"
    assert f["health.overall"]["confidence"] == "medium"
    assert "不是医学式健康结论" in " ".join(f["health.overall"]["caveats"])
    assert "proc_gen=pid999@fixture" in (f["health.overall"]["evidence_ref"] or "")
    assert f["health.overall"]["source_ts"] == now - 10.0
    wd = f["health.weakest_dimension"]
    assert wd["value"]["dimension"] == "cpu"
    assert wd["value"]["level"] == 3
    assert wd["value"]["levels"] == {"memory": 1, "cpu": 3, "queue": 2}
    assert wd["denominator"] == "dimensions=3"
    assert "非因果结论" in " ".join(wd["caveats"])
    ic = f["health.issues_count"]
    assert ic["value"] == 3 and ic["unit"] == "条"
    assert ic["denominator"] == "alerts=1,deviations=2"
    assert "不等于全部健康问题" in " ".join(ic["caveats"])
    assert snap["missing"] == []

    _make_health_root(root, now, ts_delta=-1000.0)
    stale = PSR.build_self_report_snapshot(
        root=str(root), keys=["health.overall", "health.weakest_dimension",
                              "health.issues_count"], ttl_s=30, now=now)
    for _k in ("health.overall", "health.weakest_dimension",
               "health.issues_count"):
        _f = stale["facts"][_k]
        assert _f["status"] == "stale" and _f["confidence"] == "low"
        assert _f["value"] is not None
        _cav = " ".join(_f["caveats"])
        assert "1000" in _cav and "ttl_s=30" in _cav, (_k, _cav)

    _make_health_root(root, now, ts_delta=1000.0)
    future = PSR.build_self_report_snapshot(
        root=str(root), keys=["health.overall", "health.weakest_dimension",
                              "health.issues_count"], ttl_s=30, now=now)
    for _k in ("health.overall", "health.weakest_dimension",
               "health.issues_count"):
        _f = future["facts"][_k]
        assert _f["status"] == "stale" and _f["confidence"] == "low"
        assert _f["value"] is not None
        _cav = " ".join(_f["caveats"])
        assert "1000" in _cav and "ttl_s=30" in _cav, (_k, _cav)

    empty = tmp_path / "empty_root"
    empty.mkdir()
    for _rn, _r in (("missing", empty),
                    ("corrupt", _make_health_root(tmp_path / "corrupt", now))):
        if _rn == "corrupt":
            _write(_r / "data" / "monitor" / "health_snapshot.json", "{bad")
        _s = PSR.build_self_report_snapshot(
            root=str(_r), keys=["health.overall", "health.weakest_dimension",
                                "health.issues_count"], ttl_s=30, now=now)
        for _k in ("health.overall", "health.weakest_dimension",
                   "health.issues_count"):
            _f = _s["facts"][_k]
            assert _f["status"] == "unknown" and _f["confidence"] == "none"
            assert _f["value"] is None and _f["error"]


# ============================================================ T5 scan
def test_t5_scan_latest_and_fail(tmp_path):
    now = 1800000000.0
    root = tmp_path / "scan_root"
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260101_000000.json",
                {"run_id": "run_old", "generated_at": now - 99999,
                 "code_version": "cv_old", "criteria_version": "cr_old",
                 "items": [{"severity": "high"}] * 10})
    _write_json(root / "data" / "reports" / "code_review"
                / "run_20260201_000000.json",
                {"run_id": "run_new", "generated_at": now - 5,
                 "code_version": "cv_new", "criteria_version": "cr_new",
                 "items": [{"severity": "high"}, {"severity": "HIGH"},
                           {"severity": "medium"}, {"severity": "low"},
                           {"severity": "warning"}, {"severity": "bogus"}]})
    _make_audit_root(root, now, {
        "schema": "audit_problem_pool/345.v2", "snapshot_day": "20260201",
        "generated_at": now - 6, "entries": [
            {"status": "open"}, {"status": "claimed"}, {"status": "fixed"}]})
    snap = PSR.build_self_report_snapshot(
        root=str(root), keys=["scan.raw.total", "scan.raw.high",
                              "scan.raw.medium", "scan.raw.low",
                              "problem_pool.total"], now=now)
    f = snap["facts"]
    assert f["scan.raw.total"]["value"] == 6
    assert f["scan.raw.high"]["value"] == 2
    assert f["scan.raw.medium"]["value"] == 2
    assert f["scan.raw.low"]["value"] == 1
    for _k in ("scan.raw.total", "scan.raw.high", "scan.raw.medium",
               "scan.raw.low"):
        _f = f[_k]
        assert _f["status"] == "derived" and _f["confidence"] == "medium"
        assert _f["source_ts"] == now - 5
        assert "items=6" in (_f["denominator"] or "")
        _cav = " ".join(_f["caveats"])
        assert "扫描器原始候选，不是已确认缺陷" in _cav
        assert "high/medium/low 是扫描器标签，未逐条证实" in _cav
        assert "cv_new" in _cav and "cr_new" in _cav
        assert "run_id=run_new" in (_f["evidence_ref"] or "")
        assert _f["coverage"] is None
    assert f["problem_pool.total"]["value"] == 3
    assert f["problem_pool.total"]["value"] != f["scan.raw.total"]["value"]
    assert "不能与 scan.raw 当同一本账" in " ".join(
        f["problem_pool.total"]["caveats"])

    root_bad = tmp_path / "scan_bad"
    _write_json(root_bad / "data" / "reports" / "code_review"
                / "run_20260101_000000.json",
                {"run_id": "run_old", "generated_at": now - 100,
                 "items": [{"severity": "high"}]})
    _write_json(root_bad / "data" / "reports" / "code_review"
                / "run_20260201_000000.json", "{corrupt-latest")
    snap_bad = PSR.build_self_report_snapshot(
        root=str(root_bad), keys=["scan.raw.total", "scan.raw.high",
                                  "scan.raw.medium", "scan.raw.low"], now=now)
    for _k in ("scan.raw.total", "scan.raw.high", "scan.raw.medium",
               "scan.raw.low"):
        _f = snap_bad["facts"][_k]
        assert _f["status"] == "unknown" and _f["value"] is None
        assert _f["error"]

    root_ic = tmp_path / "scan_item_count"
    _write_json(root_ic / "data" / "reports" / "code_review"
                / "run_20260201_000000.json",
                {"run_id": "run_ic", "generated_at": now - 2,
                 "item_count": 9, "items": "not-a-list"})
    snap_ic = PSR.build_self_report_snapshot(
        root=str(root_ic), keys=["scan.raw.total", "scan.raw.high"], now=now)
    assert snap_ic["facts"]["scan.raw.total"]["value"] == 9
    assert snap_ic["facts"]["scan.raw.high"]["status"] == "unknown"


# ============================================================ T6 problem_pool/self_check/evidence
def test_t6_problem_pool_self_check_evidence(tmp_path):
    now = 1800000000.0
    audit = {
        "schema": "audit_problem_pool/345.v2", "snapshot_day": "20260201",
        "generated_at": now - 6, "code_version": "cov_aud",
        "criteria_version": "cra_aud", "total_entries": 4,
        "entries": [
            {"status": "open",
             "attribution": {"source_line_state": "ok"}},
            {"status": "claimed",
             "attribution": {"source_line_state": "absent"}},
            {"status": "fixed",
             "attribution": {"source_line_state": "unreadable"}},
            {"status": "open", "attribution": {}},
        ],
    }
    root = _make_audit_root(tmp_path / "audit_derived", now, audit)
    keys = ["problem_pool.total", "problem_pool.by_status",
            "problem_pool.verified", "problem_pool.fixed",
            "problem_pool.claimed", "problem_pool.evidence_coverage",
            "self_check.confirmed_defects"]
    snap = PSR.build_self_report_snapshot(root=str(root), keys=keys, now=now)
    f = snap["facts"]
    assert f["problem_pool.total"]["value"] == 4
    assert f["problem_pool.total"]["source_ts"] == now - 6
    assert "schema=audit_problem_pool/345.v2" in (
        f["problem_pool.total"]["evidence_ref"] or "")
    assert f["problem_pool.by_status"]["value"] == {
        "open": 2, "claimed": 1, "fixed": 1}
    assert "claimed 不等于已修复/已行动" in " ".join(
        f["problem_pool.by_status"]["caveats"])
    assert f["problem_pool.verified"]["value"] == 0
    assert f["problem_pool.fixed"]["value"] == 1
    assert f["problem_pool.claimed"]["value"] == 1
    _cav = " ".join(f["problem_pool.verified"]["caveats"])
    assert "verified 才计已验证" in _cav
    assert "fixed 不等于 verified/已修复" in _cav
    assert "claimed 不等于已行动" in _cav
    assert f["self_check.confirmed_defects"]["value"] == 0
    _sc_cav = " ".join(f["self_check.confirmed_defects"]["caveats"])
    assert "不等于没有候选" in _sc_cav
    assert "扫描候选/claimed/fixed 均不计入" in _sc_cav
    ev = f["problem_pool.evidence_coverage"]
    assert ev["value"] == {"total": 4, "ok": 1, "absent": 1,
                           "unreadable": 1, "missing": 1}
    assert ev["coverage"] == pytest.approx(0.25)
    assert ev["denominator"] == "total=4"
    _ev_cav = " ".join(ev["caveats"])
    assert "证据覆盖率=ok/total" in _ev_cav
    assert "旧文件无 493.484 D1 哈希时按 source_line_state 统计" in _ev_cav
    assert sum(ev["value"][k] for k in ("ok", "absent", "unreadable", "missing")) == 4

    audit_top = dict(audit)
    audit_top["evidence_coverage"] = {"total": 4, "ok": 2, "absent": 1,
                                      "unreadable": 1, "missing": 0}
    _make_audit_root(root, now, audit_top)
    snap_top = PSR.build_self_report_snapshot(
        root=str(root), keys=["problem_pool.evidence_coverage"], now=now)
    ev2 = snap_top["facts"]["problem_pool.evidence_coverage"]
    assert ev2["value"] == audit_top["evidence_coverage"]
    assert ev2["coverage"] == pytest.approx(0.5)
    assert ev2["evidence_ref"] == "audit.evidence_coverage"

    _make_audit_root(root, now + 1, "{bad-audit")
    snap_bad = PSR.build_self_report_snapshot(root=str(root), keys=keys,
                                              now=now + 1)
    for _k in keys:
        _f = snap_bad["facts"][_k]
        assert _f["status"] == "unknown" and _f["value"] is None and _f["error"], _k


# ============================================================ T7 patch_queue
def test_t7_patch_queue_privacy_and_downgrade(tmp_path):
    now = 1800000000.0
    root = _make_full_fixture(tmp_path / "proj", now)
    pending_path = root / "data" / "patches" / "pending_patches.json"
    mtime = os.stat(str(pending_path)).st_mtime
    keys = ["patch_queue.total", "patch_queue.pending",
            "patch_queue.pending_high", "patch_queue.verified",
            "patch_queue.approved", "patch_queue.invalid_approved"]
    snap = PSR.build_self_report_snapshot(root=str(root), keys=keys, now=now)
    f = snap["facts"]
    assert f["patch_queue.total"]["value"] == 4
    assert f["patch_queue.pending"]["value"] == 1
    assert f["patch_queue.pending_high"]["value"] == 1
    assert f["patch_queue.verified"]["value"] == 3
    assert f["patch_queue.approved"]["value"] == 1
    assert f["patch_queue.invalid_approved"]["value"] == 1
    assert f["patch_queue.total"]["source_ts"] == pytest.approx(mtime)
    ver = f["patch_queue.verified"]
    assert ver["status"] == "downgraded" and ver["confidence"] == "low"
    _vc = " ".join(ver["caveats"])
    assert "verified≠approved" in _vc
    assert "P1-01/EXT-02-04" in _vc
    assert "verified 不计 confirmed" in _vc
    _ac = " ".join(f["patch_queue.approved"]["caveats"])
    assert "只有人工正面批准才计 approved" in _ac
    assert "不把 verified 当 approved" in _ac
    assert "不贴补丁正文" in _ac
    _ic = " ".join(f["patch_queue.invalid_approved"]["caveats"])
    assert "fail-closed" in _ic
    blob = json.dumps(snap, ensure_ascii=False)
    for _marker in ("UNIQUE_ORIG_49485", "UNIQUE_MOD_49485",
                    "UNIQUE_DIFF_49485", "original_code", "modified_code"):
        assert _marker not in blob, _marker
    assert "pending/高风险只是队列状态，不等于不可修" in " ".join(
        f["patch_queue.pending"]["caveats"])

    root_bad = tmp_path / "pending_bad"
    _write_json(root_bad / "data" / "patches" / "pending_patches.json", {})
    snap_bad = PSR.build_self_report_snapshot(root=str(root_bad), keys=keys,
                                              now=now)
    for _k in keys:
        _f = snap_bad["facts"][_k]
        assert _f["status"] == "unknown" and _f["value"] is None and _f["error"], _k

    empty_root = tmp_path / "pending_missing"
    empty_root.mkdir()
    snap_missing = PSR.build_self_report_snapshot(
        root=str(empty_root), keys=keys, now=now)
    for _k in keys:
        assert snap_missing["facts"][_k]["status"] == "unknown"
        assert snap_missing["facts"][_k]["value"] is None


# ============================================================ T8 funnel/quality/learning
def test_t8_funnel_quality_learning(tmp_path):
    now = 1800000000.0
    root = _make_full_fixture(tmp_path / "proj", now)
    keys = ["repair_funnel.24h", "repair_funnel.7d", "quality.historical",
            "learning.code_learning", "learning.verify_feedback"]
    snap = PSR.build_self_report_snapshot(
        root=str(root), keys=keys, ttl_s=30, now=now)
    f = snap["facts"]
    v24 = f["repair_funnel.24h"]["value"]
    assert v24["rounds"] == 1 and v24["candidate"] == 2
    assert v24["admitted"] == 1 and v24["processed"] == 1
    assert v24["submitted"] == 1 and v24["submitted_to_approval"] == 1
    assert v24["llm_attempted"] == 1 and v24["llm_verified"] == 1
    assert v24["repaired"] == 1
    assert v24["parse_errors"] == 1
    assert f["repair_funnel.24h"]["denominator"] == "rows=1"
    assert f["repair_funnel.24h"]["source_ts"] == now - 3600
    _c24 = " ".join(f["repair_funnel.24h"]["caveats"])
    assert "llm_attempted 是尝试数不是成功数" in _c24
    assert "submitted≠repaired" in _c24
    assert "P1-01/EXT-02-04" in _c24
    assert "有效行数" in _c24 and "无 rounds 字段" in _c24
    v7 = f["repair_funnel.7d"]["value"]
    assert v7["rounds"] == 2 and v7["candidate"] == 6
    assert v7["admitted"] == 4 and v7["processed"] == 3
    assert v7["submitted"] == 3 and v7["submitted_to_approval"] == 3
    assert v7["llm_attempted"] == 3 and v7["llm_verified"] == 3
    assert v7["repaired"] == 3
    assert v7["parse_errors"] == 1
    assert f["repair_funnel.7d"]["denominator"] == "rows=2"
    assert f["repair_funnel.7d"]["source_ts"] == now - 3600

    q = f["quality.historical"]
    assert q["status"] == "derived" and q["confidence"] == "medium"
    assert q["value"] == {
        "total": 20, "applied": 15, "verified": 10,
        "real_effectiveness_computable": 5, "real_fix_rate": 0.9444,
        "verifiable_rate": 0.5, "fix_rate_gap": -0.1, "fake_pass": 1,
        "bad": 2, "unverifiable": 3, "not_applied": 5, "avg_score": 88.5}
    assert q["coverage"] == pytest.approx(0.25)
    assert q["denominator"] == "total=20"
    assert q["source_ts"] is not None
    _qc = " ".join(q["caveats"])
    assert "历史归档" in _qc and "不代表当前活跃闭环修复率" in _qc
    assert "verifiable_rate/fix_rate_gap" in _qc
    assert "94.44%" in _qc

    cl = f["learning.code_learning"]
    assert cl["status"] == "derived" and cl["confidence"] == "medium"
    assert cl["value"] == {
        "state": "ok", "understood": 30, "total_methods": 60,
        "mastery_pct": 50.0, "age_sec": 12.5, "source": "live",
        "reason": ""}
    assert cl["denominator"] == "total_methods=60"
    assert cl["coverage"] == pytest.approx(0.5)
    snap_stale = PSR.build_self_report_snapshot(
        root=str(root), keys=["learning.code_learning"], ttl_s=30,
        now=now + 1000.0)
    cl_stale = snap_stale["facts"]["learning.code_learning"]
    assert cl_stale["status"] == "stale" and cl_stale["confidence"] == "low"
    assert cl_stale["value"]["understood"] == 30

    vf = f["learning.verify_feedback"]
    assert vf["status"] == "downgraded" and vf["confidence"] == "low"
    assert vf["value"]["applied_total"] == 4
    assert vf["value"]["passed_true"] == 1
    assert vf["value"]["passed_false"] == 1
    assert vf["value"]["passed_none"] == 2
    assert vf["value"]["last_at"] == 200.0
    assert vf["value"]["unmapped"] is None
    assert vf["value"]["ambiguous"] is None
    assert vf["value"]["written"] is None
    assert vf["source_ts"] == 200.0
    _vfc = " ".join(vf["caveats"])
    assert "不得当 0" in _vfc and "LOG-03-01" in _vfc

    empty = tmp_path / "empty_t8"
    empty.mkdir()
    snap_missing = PSR.build_self_report_snapshot(root=str(empty), keys=keys,
                                                  now=now)
    for _k in keys:
        _f = snap_missing["facts"][_k]
        assert _f["status"] == "unknown" and _f["value"] is None and _f["error"], _k


# ============================================================ T9 identity/session/global
def test_t9_identity_session_scope(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_health_root(tmp_path / "proj", now, current_user="测试")
    ctx = dict(CTX)
    ctx_before = copy.deepcopy(ctx)
    snap = PSR.build_self_report_snapshot(
        root=str(root), session_ctx=ctx,
        keys=["identity.session", "identity.presence_global", "session.scope"],
        now=now)
    f = snap["facts"]
    ids = f["identity.session"]
    assert ids["status"] == "confirmed" and ids["confidence"] == "high"
    assert ids["source"] == "session_ctx"
    assert ids["value"] == {
        "user_name": "控制台用户A", "actor_role": "owner",
        "session_id": "self_report_regression_20270101", "is_test": True,
        "identity_source": "console"}
    assert "is_test=true 只代表本会话" in " ".join(ids["caveats"])
    assert ctx == ctx_before, "不得修改 session_ctx"
    pg = f["identity.presence_global"]
    assert pg["status"] == "downgraded" and pg["confidence"] == "low"
    assert pg["value"] == "测试"
    assert "不得当当前用户" in " ".join(pg["caveats"])
    assert ids["value"]["user_name"] == "控制台用户A"
    sc = f["session.scope"]
    assert sc["status"] == "confirmed" and sc["confidence"] == "high"
    assert sc["value"] == {"session_id": "self_report_regression_20270101",
                           "is_test": True, "actor_role": "owner"}
    assert "不读 personas.json" in " ".join(sc["caveats"])

    opened = []
    _real_open = open

    def _no_personas_open(file, *a, **k):
        _s = str(file).lower()
        opened.append(_s)
        if "personas.json" in _s:
            raise AssertionError("must not read personas.json")
        return _real_open(file, *a, **k)

    with monkeypatch.context() as m:
        m.setattr("builtins.open", _no_personas_open)
        snap2 = PSR.build_self_report_snapshot(
            root=str(root), session_ctx=dict(CTX),
            keys=["identity.session", "session.scope"], now=now)
    assert snap2["facts"]["identity.session"]["status"] == "confirmed"
    assert not [p for p in opened if "personas.json" in p]

    snap_none = PSR.build_self_report_snapshot(
        root=str(root), session_ctx=None,
        keys=["identity.session", "session.scope"], now=now)
    assert snap_none["facts"]["identity.session"]["status"] == "unknown"
    assert snap_none["facts"]["identity.session"]["value"] is None
    assert snap_none["facts"]["identity.session"]["error"]
    assert snap_none["facts"]["identity.session"]["source"] == "session_ctx"
    assert snap_none["facts"]["session.scope"]["status"] == "unknown"

    snap_missing = PSR.build_self_report_snapshot(
        root=str(root), session_ctx={"user_name": "A", "session_id": "s1"},
        keys=["identity.session", "session.scope"], now=now)
    assert snap_missing["facts"]["identity.session"]["status"] == "unknown"
    assert "is_test" in snap_missing["facts"]["identity.session"]["error"]
    assert snap_missing["facts"]["session.scope"]["status"] == "unknown"

    snap_scope = PSR.build_self_report_snapshot(
        root=str(root), session_ctx={"session_id": "s1", "is_test": False},
        keys=["identity.session", "session.scope"], now=now)
    assert snap_scope["facts"]["session.scope"]["status"] == "confirmed"
    assert snap_scope["facts"]["identity.session"]["status"] == "unknown"
    assert "user_name" in snap_scope["facts"]["identity.session"]["error"]


# ============================================================ T10 read-only / fail-closed / sentinels
def test_t10_readonly_and_fail_closed(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_full_fixture(tmp_path / "proj", now)
    before = _tree(root)
    opened = []
    _real_open = open

    def _spy_open(file, mode="r", *a, **k):
        opened.append((str(file), str(mode)))
        if any(_ch in str(mode) for _ch in "wax+"):
            raise AssertionError("write-mode open forbidden: %s %s" % (file, mode))
        return _real_open(file, mode, *a, **k)

    def _boom(*a, **k):
        raise AssertionError("forbidden side-effect sentinel called")

    import nucleus.reasoning.PatchManager as PM_MOD
    import nucleus.reporting.report_bus as RB_MOD
    import nucleus.action_dispatcher as AD_MOD
    import nucleus.reasoning.SafeEvolutionExecutor as SEE_MOD

    with monkeypatch.context() as m:
        m.setattr("builtins.open", _spy_open)
        for _name in ("remove", "unlink", "replace", "rename", "mkdir",
                      "makedirs", "rmdir"):
            m.setattr(os, _name, _boom)
        m.setattr(socket, "socket", _boom)
        m.setattr(socket, "create_connection", _boom)
        m.setattr(subprocess, "Popen", _boom)
        m.setattr(subprocess, "run", _boom)
        m.setattr(subprocess, "check_output", _boom)
        m.setattr(PM_MOD.PatchManager, "save_pending_patch", _boom)
        m.setattr(PM_MOD.PatchManager, "approve_patch", _boom)
        m.setattr(PM_MOD.PatchManager, "approve_patch_by_id", _boom)
        m.setattr(PM_MOD.PatchManager, "apply_approved_once", _boom)
        m.setattr(PM_MOD.PatchManager, "approve_all_patches", _boom)
        m.setattr(PM_MOD.PatchManager, "apply_all_pending", _boom)
        m.setattr(RB_MOD.ReportBus, "mark_consumed", _boom)
        m.setattr(AD_MOD, "dispatch", _boom, raising=False)
        m.setattr(SEE_MOD.SafeEvolutionExecutor, "run_in_subprocess", _boom)
        m.setattr(SEE_MOD.SafeEvolutionExecutor, "run_runtime_guided_review", _boom)
        m.setattr(config, "M49485_SELF_REPORT_BUS", True)
        snap = PSR.build_self_report_snapshot(
            root=str(root), session_ctx=dict(CTX), now=now, ttl_s=30)
        fact = PSR.SelfReportBus().get_fact(
            "health.overall", root=str(root), now=now)
    assert snap["facts"]["health.overall"]["status"] == "derived"
    assert fact == snap["facts"]["health.overall"]
    assert opened and all(
        _m in ("r", "rb", "rt") for _, _m in opened), opened
    assert all(os.path.abspath(_p).lower().startswith(str(root).lower())
               for _p, _ in opened), opened
    assert _tree(root) == before

    # 各类损坏/异常输入收敛为 unknown/警告，不抛异常
    bad_cases = []
    r_dir = tmp_path / "bad_dir"
    (r_dir / "data" / "monitor" / "health_snapshot.json").mkdir(parents=True)
    bad_cases.append(r_dir)
    r_badjson = tmp_path / "bad_json"
    _write(r_badjson / "data" / "monitor" / "health_snapshot.json", "{bad")
    _write(r_badjson / "data" / "patches" / "pending_patches.json", "{bad")
    _write(r_badjson / "data" / "reports" / "audit" / "audit_20260201.json", "{bad")
    _write(r_badjson / "data" / "reports" / "code_review"
           / "run_20260201_000000.json", "{bad")
    _write(r_badjson / "data" / "evolution" / "patch_quality_report.json", "{bad")
    _write(r_badjson / "data" / "evolution" / "verify_feedback_ledger.json", "{bad")
    _write(r_badjson / "data" / "reports" / "evolution"
           / "repair_funnel.jsonl", "bad-line-1\n{bad-line-2\n")
    bad_cases.append(r_badjson)
    r_nondict = tmp_path / "non_dict"
    _write_json(r_nondict / "data" / "monitor" / "health_snapshot.json", [])
    _write_json(r_nondict / "data" / "patches" / "pending_patches.json", {})
    _write_json(r_nondict / "data" / "reports" / "audit"
                / "audit_20260201.json", [])
    _write_json(r_nondict / "data" / "reports" / "code_review"
                / "run_20260201_000000.json", [])
    _write_json(r_nondict / "data" / "evolution"
                / "patch_quality_report.json", [])
    _write_json(r_nondict / "data" / "evolution"
                / "verify_feedback_ledger.json", [])
    bad_cases.append(r_nondict)
    r_empty_files = tmp_path / "empty_files"
    for _rel in ("data/monitor/health_snapshot.json",
                 "data/patches/pending_patches.json",
                 "data/reports/audit/audit_20260201.json",
                 "data/reports/code_review/run_20260201_000000.json",
                 "data/evolution/patch_quality_report.json",
                 "data/evolution/verify_feedback_ledger.json",
                 "data/reports/evolution/repair_funnel.jsonl"):
        _write(r_empty_files / _rel, "")
    bad_cases.append(r_empty_files)
    for _br in bad_cases:
        _s = PSR.build_self_report_snapshot(
            root=str(_br), session_ctx=dict(CTX), now=now)
        assert _s["schema_version"] == "self_report/1"
        assert set(_s["facts"].keys()) == set(ALL_FACT_KEYS)
        assert _s["warnings"], _br
        for _k in ("health.overall", "patch_queue.total",
                   "problem_pool.total", "scan.raw.total",
                   "quality.historical", "learning.verify_feedback"):
            assert _s["facts"][_k]["status"] == "unknown", (_br, _k)
            assert _s["facts"][_k]["value"] is None
            assert _s["facts"][_k]["error"]


# ============================================================ T11 keys/get_fact/once
def test_t11_keys_filter_get_fact_and_single_read(tmp_path, monkeypatch):
    now = 1800000000.0
    root = _make_full_fixture(tmp_path / "proj", now)
    opened = []
    _real_open = open

    def _spy_open(file, mode="r", *a, **k):
        opened.append(str(file))
        return _real_open(file, mode, *a, **k)

    bus = PSR.SelfReportBus()
    with monkeypatch.context() as m:
        m.setattr(config, "M49485_SELF_REPORT_BUS", True)
        m.setattr("builtins.open", _spy_open)
        snap = bus.snapshot(
            root=str(root), session_ctx=dict(CTX),
            keys=["health.overall", "patch_queue.verified"],
            ttl_s=30, now=now)
        opened_only = list(opened)
        opened.clear()
        snap_unknown = bus.snapshot(
            root=str(root), keys=["no.such.key"], now=now)
        opened_unknown = list(opened)
        opened.clear()
        snap_health3 = bus.snapshot(
            root=str(root), keys=["health.overall",
                                  "health.weakest_dimension",
                                  "health.issues_count"], now=now)
        opened_health3 = list(opened)
        opened.clear()
        fact = bus.get_fact("health.overall", root=str(root), now=now)
        opened_fact = list(opened)
    assert set(snap["facts"].keys()) == {"health.overall", "patch_queue.verified"}
    assert {s["name"] for s in snap["sources"]} == {
        "health_snapshot", "pending_patches"}
    assert len(opened_only) == 2 and len(set(opened_only)) == 2
    assert len(snap_unknown["facts"]) == 1
    assert snap_unknown["facts"]["no.such.key"]["error"] == "unknown_fact_key"
    assert snap_unknown["missing"] == ["no.such.key"]
    assert snap_unknown["sources"] == [] and opened_unknown == []
    assert len(snap_health3["sources"]) == 1 and len(opened_health3) == 1
    assert fact == snap["facts"]["health.overall"]
    assert len(opened_fact) == 1

    health_ref = [s for s in snap["sources"] if s["name"] == "health_snapshot"][0]
    with open(str(root / "data" / "monitor" / "health_snapshot.json"), "rb") as _f:
        _bytes = _f.read()
    assert health_ref["sha256"] == hashlib.sha256(_bytes).hexdigest()
    assert health_ref["path"] == "data/monitor/health_snapshot.json"
    assert health_ref["readonly"] is True

    snap_ttl = PSR.build_self_report_snapshot(
        root=str(root), keys=["health.overall"], ttl_s=50, now=now + 100.0)
    assert snap_ttl["facts"]["health.overall"]["status"] == "stale"
    snap_ttl2 = PSR.build_self_report_snapshot(
        root=str(root), keys=["health.overall"], ttl_s=200, now=now + 100.0)
    assert snap_ttl2["facts"]["health.overall"]["status"] == "derived"
    assert snap_ttl["generated_at"] == PSR._m49485_iso(now + 100.0)
    assert snap_ttl["facts"]["health.overall"]["as_of"] == PSR._m49485_iso(now - 10.0)

    snap_empty = bus.snapshot(root=str(root), keys=[], now=now)
    assert snap_empty["facts"] == {} and snap_empty["sources"] == []
    assert snap_empty["missing"] == []

    root_empty = tmp_path / "missing_root"
    root_empty.mkdir()
    snap_missing = PSR.build_self_report_snapshot(
        root=str(root_empty), keys=["no.such.key", "health.overall"], now=now)
    assert snap_missing["missing"] == ["health.overall", "no.such.key"]


# ============================================================ T12 CLI
def _run_cli(args, cwd=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run([sys.executable, "-m", "tools.m49485_self_report_snapshot"]
                          + list(args), cwd=str(cwd or ROOT), env=env,
                          capture_output=True, text=True)


def test_t12_cli_json_human_and_root_errors(tmp_path):
    now = 1800000000.0
    root = _make_full_fixture(tmp_path / "proj", now)
    before = _tree(root)
    cp = _run_cli(["--root", str(root), "--json", "--now", str(now)])
    assert cp.returncode == 0, cp.stderr
    snap = json.loads(cp.stdout)
    assert snap["schema_version"] == "self_report/1"
    assert set(snap["facts"].keys()) == set(ALL_FACT_KEYS)
    assert snap["facts"]["health.overall"]["value"] == "gate=OPEN 6/7（⑦未判）"
    assert isinstance(snap["sources"], list) and snap["sources"]
    assert _tree(root) == before

    cph = _run_cli(["--root", str(root), "--now", str(now)])
    assert cph.returncode == 0, cph.stderr
    out = cph.stdout
    assert "health.overall | derived/medium |" in out
    assert "汇总: schema=self_report/1" in out
    assert "只读快照" in out and "未写入任何文件" in out
    assert _tree(root) == before

    missing = tmp_path / "no_such_root"
    cp_m = _run_cli(["--root", str(missing), "--json"])
    assert cp_m.returncode == 2
    assert cp_m.stderr.strip() and "Traceback" not in cp_m.stderr
    assert not missing.exists()

    file_root = tmp_path / "a_file.txt"
    _write(file_root, "x")
    cp_f = _run_cli(["--root", str(file_root), "--json"])
    assert cp_f.returncode == 2
    assert cp_f.stderr.strip() and "Traceback" not in cp_f.stderr

    cwd = tmp_path / "import_cwd"
    cwd.mkdir()
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cp_i = subprocess.run(
        [sys.executable, "-c", "import tools.m49485_self_report_snapshot"],
        cwd=str(cwd), env=env, capture_output=True, text=True)
    assert cp_i.returncode == 0, cp_i.stderr
    assert list(cwd.iterdir()) == []


# ============================================================ T13 诚实 / 全缺失
def test_t13_all_missing_honest(tmp_path):
    now = 1800000000.0
    empty = tmp_path / "empty_root"
    empty.mkdir()
    snap = PSR.build_self_report_snapshot(root=str(empty), now=now)
    assert snap["schema_version"] == "self_report/1"
    assert set(snap["facts"].keys()) == set(ALL_FACT_KEYS)
    for _k, _f in snap["facts"].items():
        assert _f["status"] == "unknown", _k
        assert _f["confidence"] == "none", _k
        assert _f["value"] is None, _k
        assert _f["error"], _k
    assert snap["missing"] == sorted(ALL_FACT_KEYS)
    blob = json.dumps(snap, ensure_ascii=False)
    for _w in BANNED_WORDS:
        assert _w not in blob, _w
    assert "original_code" not in blob and "modified_code" not in blob
    for _secret in ("api_key", "password", "secret_token"):
        assert _secret not in blob.lower(), _secret
    assert snap["facts"]["health.overall"]["value"] is None
    assert snap["facts"]["health.overall"]["value"] not in ("良好", "正常", "healthy")

    root_empty_pending = tmp_path / "empty_pending"
    _write_json(root_empty_pending / "data" / "patches"
                / "pending_patches.json", [])
    snap_pending = PSR.build_self_report_snapshot(
        root=str(root_empty_pending),
        keys=["patch_queue.approved", "patch_queue.total"], now=now)
    ap = snap_pending["facts"]["patch_queue.approved"]
    assert ap["value"] == 0 and ap["status"] == "derived"
    _ac = " ".join(ap["caveats"])
    assert "人工" in _ac and "approved=0" in _ac


# ============================================================ T14 编译
def test_t14_dual_interpreter_py_compile(tmp_path):
    files = [
        "config.py",
        "organs/brain/PulseSelfReport.py",
        "tools/m49485_self_report_snapshot.py",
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


# ============================================================ T15 隔离/默认关冒烟
def test_t15_default_off_smoke_and_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49485_SELF_REPORT_BUS", False)
    bus = PSR.SelfReportBus()
    snap = bus.snapshot(root=str(tmp_path), now=1800000000.0)
    assert snap["facts"] == {} and snap["sources"] == []
    assert "self_report_bus_disabled" in snap["warnings"]
    assert hasattr(PSR, "legs_learn_provider")
    assert hasattr(PSR, "code_learning_provider")
    assert hasattr(PSR, "self_awareness_provider")
    assert hasattr(PSR, "build_self_report_answer")
    assert hasattr(PSR, "extract_code_evidence")
    assert hasattr(PSR, "build_code_reasoning_answer")
    prod_root = os.path.abspath(os.path.join(
        "D:" + os.sep, "xinrenlei", "tongtong-pulse-v9")).lower()
    assert os.path.abspath(ROOT).lower() != prod_root
    assert not os.path.abspath(str(tmp_path)).lower().startswith(
        os.path.abspath(ROOT).lower() + os.sep)
    _tp = os.path.abspath(str(tmp_path)).lower()
    import tempfile
    _sys_tmp = os.path.abspath(tempfile.gettempdir()).lower()
    assert os.path.commonpath([_tp, _sys_tmp]) == _sys_tmp
