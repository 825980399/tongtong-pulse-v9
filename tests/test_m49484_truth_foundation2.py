# -*- coding: utf-8 -*-
"""★493.484 A203-P0 真相地基二 必测 T1–T15（全部 tmp 隔离，不碰生产 data/logs）。"""
from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import types

import pytest

import config
from nucleus import audit_problem_pool as APP
from nucleus import audit_problem_pool_consumer as AC
import nucleus.exploration_audit as EA
import nucleus.self_inspector as SI
import nucleus.probe_registry as PR
import nucleus.parallel_scheduler as PS
import nucleus.tooling_runner as TR

EL = importlib.import_module("nucleus.evolution.EvolutionLoop")
PM_MOD = importlib.import_module("nucleus.reasoning.PatchManager")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sha1_text(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def _write(path, text: str) -> None:
    _p = str(path)
    _d = os.path.dirname(_p)
    if _d:
        os.makedirs(_d, exist_ok=True)
    with open(_p, "w", encoding="utf-8", newline="\n") as _f:
        _f.write(text)


def _read_json(path):
    with open(str(path), encoding="utf-8") as _f:
        return json.load(_f)


def _issue(file: str, method: str, line: int, itype: str, severity: str,
           desc: str = "夹具问题"):
    return {"file": file, "method": method, "line": line, "type": itype,
            "severity": severity, "description": desc, "message": desc}


def _gate_absent(monkeypatch):
    monkeypatch.setattr(APP, "_m349_gate_field", lambda: "ABSENT")


def _git_stub(monkeypatch, commit: str):
    APP._M49482_GIT_COMMIT_CACHE.clear()
    calls = []

    class _R:
        returncode = 0
        stdout = commit + "\n"
        stderr = ""

    def _run(*a, **k):
        calls.append(1)
        return _R()

    monkeypatch.setattr(APP.subprocess, "run", _run)
    return calls


# ============================================================ T1 配置默认
def test_t1_config_defaults():
    for _n in ("M49482_POOL_EVIDENCE_HASH", "M49482_POOL_COUNTS_LEDGER",
               "M49482_CANDIDATE_REJUDGE", "M49482_L2A_DICT_AUTOREFRESH"):
        assert getattr(config, _n) is False, _n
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
               "M49482_RFL_LOG_TOPRATE"):
        assert getattr(config, _n) is False, _n
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.ENABLE_M49468_ENGINE_CANCEL is False
    assert config.ENABLE_AUDIT_POOL_PERSIST is True


# ============================================================ T2 D1 正常行
def test_t2_d1_normal_line(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    long_line = "L" * 200
    _write(root / "pkg" / "mod.py",
           "def alpha():\n    return 1\n" + long_line + "\n   \n")
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", True)
    _gate_absent(monkeypatch)
    calls = _git_stub(monkeypatch, "a" * 40)

    ev = APP._m49482_evidence_read(str(root), "pkg/mod.py", 2)
    assert ev["evidence_line_state"] == "ok"
    assert ev["evidence_line_sha1"] == _sha1_text("    return 1")
    assert ev["evidence_line_preview"] == "    return 1"
    assert ev["evidence_code_commit"] == "a" * 40
    assert len(calls) == 1

    ev2 = APP._m49482_evidence_read(str(root), "pkg/mod.py", 3)
    assert ev2["evidence_line_state"] == "ok"
    assert len(ev2["evidence_line_preview"]) == 120
    assert ev2["evidence_line_preview"] == "L" * 120
    assert ev2["evidence_line_sha1"] == _sha1_text(long_line)
    assert ev2["evidence_line_sha1"] != _sha1_text(ev2["evidence_line_preview"])
    assert len(calls) == 1

    issue = _issue("pkg/mod.py", "alpha", 2, "silent_exception", "medium")
    ent = APP.entry_from_issue(issue, now=1800000000.0, root=str(root),
                               gate="ABSENT")
    assert ent["evidence_line_state"] == "ok"
    assert ent["evidence_line_sha1"] == _sha1_text("    return 1")
    assert ent["evidence_line_preview"] == "    return 1"
    assert ent["evidence_code_commit"] == "a" * 40
    att = ent["attribution"]
    assert att["source_line_state"] == "ok"
    assert att["source_line"] == "    return 1"
    for _k in ("schema", "fallback", "reasons", "locatable"):
        assert _k in att
    assert len(calls) == 1


# ============================================================ T3 D1 异常/安全
def test_t3_d1_abnormal_and_safety(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    _write(root / "pkg" / "mod.py", "line1\n\nline3\n")
    outside = tmp_path / "outside.txt"
    _write(outside, "SECRET_OUTSIDE_CONTENT\n")
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", True)
    _gate_absent(monkeypatch)

    APP._M49482_GIT_COMMIT_CACHE.clear()
    fail_calls = []

    class _Rf:
        returncode = 128
        stdout = ""
        stderr = "fatal"

    monkeypatch.setattr(APP.subprocess, "run",
                        lambda *a, **k: (fail_calls.append(1), _Rf())[1])
    assert APP._m49482_code_commit(str(root)) == "unknown"
    assert APP._m49482_code_commit(str(root)) == "unknown"
    assert len(fail_calls) == 1

    APP._M49482_GIT_COMMIT_CACHE.clear()
    ok_calls = _git_stub(monkeypatch, "b" * 40)
    for _ in range(3):
        APP._m49482_evidence_read(str(root), "pkg/mod.py", 1)
    assert len(ok_calls) == 1

    for _f, _l in (("pkg/nope.py", 1), ("pkg/mod.py", 0), ("pkg/mod.py", 99),
                   ("pkg/mod.py", 2), ("", 1), ("pkg/mod.py", "notint")):
        ev = APP._m49482_evidence_read(str(root), _f, _l)
        assert ev["evidence_line_state"] == "absent", (_f, _l, ev)
        assert ev["evidence_line_sha1"] == ""
        assert ev["evidence_line_preview"] == ""
        assert ev["evidence_code_commit"] == "b" * 40

    for _path in ("../outside.txt", str(outside)):
        ev = APP._m49482_evidence_read(str(root), _path, 1)
        assert ev["evidence_line_state"] == "unreadable", (_path, ev)
        assert ev["evidence_line_sha1"] == ""
        assert ev["evidence_line_preview"] == ""
        assert "SECRET" not in json.dumps(ev, ensure_ascii=False)

    link = root / "pkg" / "link.py"
    os.symlink(str(outside), str(link))
    ev = APP._m49482_evidence_read(str(root), "pkg/link.py", 1)
    assert ev["evidence_line_state"] == "unreadable"
    assert ev["evidence_line_preview"] == ""
    assert "SECRET" not in json.dumps(ev, ensure_ascii=False)

    bad = root / "pkg" / "bad.py"
    with open(str(bad), "wb") as _bf:
        _bf.write(b"\xff\xfe\x00bad\n")
    ev = APP._m49482_evidence_read(str(root), "pkg/bad.py", 1)
    assert ev["evidence_line_state"] == "unreadable"

    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", False)
    issue = _issue("pkg/mod.py", "m", 1, "silent_exception", "medium")
    issue["source_line"] = "old-line"
    ent = APP.entry_from_issue(issue, now=1800000000.0, root=str(root),
                               gate="ABSENT")
    assert not any(k.startswith("evidence_") for k in ent)
    assert ent["attribution"]["source_line"] == "old-line"
    assert ent["attribution"]["source_line_state"] == "ok"


# ============================================================ T4 D1 合并与覆盖
def test_t4_d1_merge_and_coverage(tmp_path, monkeypatch, caplog):
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    _write(root / "pkg" / "mod.py", "def alpha():\n    return 1\nline3\n")
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", True)
    _gate_absent(monkeypatch)
    _git_stub(monkeypatch, "c" * 40)
    now = 1800000000.0
    old_ts = now - 3600.0
    key_a = APP.make_dedup_key("pkg/mod.py", "alpha", "silent_exception")
    old_a = {
        "id": key_a, "dedup_key": key_a, "issue_type": "silent_exception",
        "severity": "medium", "file": "pkg/mod.py", "line": 3,
        "method": "alpha", "desc": "old desc", "status": "claimed",
        "first_seen_ts": old_ts, "last_seen_ts": old_ts,
        "proc_gen_first": "pg-old", "route": APP.ROUTE_PATCH_POOL,
        "attribution": {"schema": "audit_pool_attribution/350.v1",
                        "fallback": False, "reasons": [],
                        "source_line": "old", "source_line_state": "ok",
                        "locatable": True, "custom_keep": "yes"},
    }
    old_legacy = {
        "id": "legacy1", "dedup_key": "legacy1", "issue_type": "print_debug",
        "severity": "low", "file": "pkg/old.py", "line": 1, "method": "old_m",
        "desc": "legacy", "status": "open",
        "first_seen_ts": now - 7200.0, "last_seen_ts": now - 7200.0,
        "proc_gen_first": "pg-x", "route": APP.ROUTE_PATCH_POOL,
    }
    snap = APP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    _write(snap, json.dumps({"schema": APP.SCHEMA,
                             "snapshot_day": APP.day_stamp(now),
                             "generated_at": now,
                             "entries": [old_a, old_legacy]},
                            ensure_ascii=False))

    issues = [
        _issue("pkg/mod.py", "alpha", 2, "silent_exception", "medium", "new desc"),
        _issue("pkg/mod.py", "beta", 3, "print_debug", "high", "new issue"),
    ]
    caplog.clear()
    with caplog.at_level(logging.INFO):
        ret = APP.persist_pool({"issues": issues}, root=str(root),
                               audit_dir_path=str(audit), now=now)
    assert ret["state"] == "ok"
    cov = ret["evidence_coverage"]
    assert cov == {"total": 3, "ok": 2, "absent": 0,
                   "unreadable": 0, "missing": 1}
    assert cov["total"] == (cov["ok"] + cov["absent"]
                            + cov["unreadable"] + cov["missing"])

    payload = _read_json(snap)
    assert payload["evidence_coverage"] == cov
    by_key = {e["dedup_key"]: e for e in payload["entries"]}
    ent_a = by_key[key_a]
    assert ent_a["first_seen_ts"] == old_ts
    assert ent_a["status"] == "claimed"
    assert ent_a["proc_gen_first"] == "pg-old"
    assert ent_a["evidence_line_state"] == "ok"
    assert ent_a["evidence_line_sha1"] == _sha1_text("    return 1")
    assert ent_a["evidence_line_preview"] == "    return 1"
    assert ent_a["evidence_code_commit"] == "c" * 40
    att_a = ent_a["attribution"]
    assert att_a["source_line_state"] == "ok"
    assert att_a["source_line"] == "    return 1"
    assert att_a["custom_keep"] == "yes"
    assert att_a["schema"] == "audit_pool_attribution/350.v1"
    assert "evidence_line_state" not in by_key["legacy1"]
    msgs = [r.getMessage() for r in caplog.records]
    cov_lines = [m for m in msgs if "[493.484][证据覆盖]" in m]
    assert cov_lines, msgs
    assert "ok=2" in cov_lines[0] and "missing=1" in cov_lines[0]
    assert "total=3" in cov_lines[0]

    # 关：无 evidence_* 键、无 coverage、无新日志
    root2 = tmp_path / "proj2"
    audit2 = tmp_path / "audit2"
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", False)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        ret2 = APP.persist_pool(
            {"issues": [_issue("pkg/mod.py", "alpha", 2, "silent_exception",
                               "medium")]},
            root=str(root2), audit_dir_path=str(audit2), now=now)
    assert ret2["state"] == "ok"
    assert "evidence_coverage" not in ret2
    payload2 = _read_json(APP.snapshot_path(now, root=str(root2),
                                            audit_dir_path=str(audit2)))
    assert "evidence_coverage" not in payload2
    assert not any(k.startswith("evidence_")
                   for e in payload2["entries"] for k in e)
    assert not any("[493.484][证据覆盖]" in r.getMessage()
                   for r in caplog.records)


def test_t4b_report_problem_pool_keys(monkeypatch):
    monkeypatch.setattr(
        APP, "persist_pool",
        lambda report, **k: {"state": "ok", "path": "x", "total": 1,
                             "added": 1, "updated": 0, "pruned": 0,
                             "evidence_coverage": {"total": 1, "ok": 1,
                                                   "absent": 0,
                                                   "unreadable": 0,
                                                   "missing": 0},
                             "counts_ledger": {"raw_hits": 1}})
    monkeypatch.setattr(APP, "load_pool",
                        lambda *a, **k: {"state": "missing", "entries": []})
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", True)
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)
    rep = {"issues": [_issue("a.py", "m", 1, "dead_code", "high")]}
    out = EA._m345_persist_after_audit(rep, persist=True)
    assert out["problem_pool"]["evidence_coverage"]["ok"] == 1
    assert out["problem_pool"]["counts_ledger"]["raw_hits"] == 1

    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", False)
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", False)
    rep2 = {"issues": [_issue("a.py", "m", 1, "dead_code", "high")]}
    out2 = EA._m345_persist_after_audit(rep2, persist=True)
    assert "evidence_coverage" not in out2["problem_pool"]
    assert "counts_ledger" not in out2["problem_pool"]
    for _k in ("state", "path", "total", "added", "updated", "pruned", "routes"):
        assert _k in out2["problem_pool"]


# ============================================================ T5 D2 counts_ledger
def test_t5_counts_ledger_numbers(tmp_path, monkeypatch):
    import nucleus.alert_dedup as AD
    monkeypatch.setattr(AD, "should_warn_content", lambda *a, **k: (True, 0))
    monkeypatch.setattr(APP, "MAX_LOW_ENTRIES", 2)
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", False)
    _gate_absent(monkeypatch)
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    now = 1800000000.0

    old_issue = _issue("pkg/old.py", "m_old", 1, "dead_code", "high")
    seed = APP.persist_pool({"issues": [old_issue]}, root=str(root),
                            audit_dir_path=str(audit), now=now - 10.0)
    assert seed["state"] == "ok" and seed["added"] == 1
    assert "counts_ledger" not in seed

    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)
    raw = [
        old_issue, old_issue,
        _issue("pkg/n1.py", "m_n1", 2, "dead_code", "medium"),
        _issue("pkg/n1.py", "m_n1", 2, "dead_code", "medium"),
        _issue("pkg/i1.py", "m_i1", 7, "dead_code", "superbad"),
        _issue("pkg/n2.py", "m_n2", 3, "dead_code", "high"),
        _issue("pkg/l1.py", "m_l1", 4, "print_debug", "low"),
        _issue("pkg/l2.py", "m_l2", 5, "print_debug", "low"),
        _issue("pkg/l3.py", "m_l3", 6, "print_debug", "low"),
        _issue("pkg/p1.py", "m_p1", 8, "pollution", "high"),
        _issue("pkg/x1.py", "m_x1", 9, "reflection", "medium"),
        "garbage",
    ]
    ret = APP.persist_pool({"issues": raw}, root=str(root),
                           audit_dir_path=str(audit), now=now)
    assert ret["state"] == "ok"
    assert ret["total"] == 7
    assert ret["added"] == 8
    assert ret["updated"] == 3
    leg = ret["counts_ledger"]
    assert leg["raw_hits"] == 12
    assert leg["raw_by_severity"] == {"high": 4, "medium": 3,
                                      "low": 3, "invalid": 2}
    assert sum(leg["raw_by_severity"].values()) == leg["raw_hits"]
    assert leg["new_keys"] == 8
    assert leg["raw_matched"] == 3
    assert leg["added_after_cap"] == 6
    assert leg["dropped_low"] == 2
    assert leg["pool_total"] == 7
    assert sum(leg["pool_by_status"].values()) == leg["pool_total"]
    assert leg["pool_by_status"]["open"] == 7
    assert leg["pool_by_severity"] == {"high": 3, "medium": 2,
                                       "low": 1, "invalid": 1}
    assert sum(leg["pool_by_severity"].values()) == leg["pool_total"]
    assert leg["routes_raw"] == {APP.ROUTE_PATCH_POOL: 8,
                                 APP.ROUTE_OPTIMIZE_LIST: 1,
                                 APP.ROUTE_CLEANUP_QUEUE: 3}
    assert sum(leg["routes_raw"].values()) == leg["raw_hits"]
    assert leg["routes_pool"] == {APP.ROUTE_PATCH_POOL: 4,
                                  APP.ROUTE_OPTIMIZE_LIST: 1,
                                  APP.ROUTE_CLEANUP_QUEUE: 2}
    assert sum(leg["routes_pool"].values()) == leg["pool_total"]

    payload = _read_json(APP.snapshot_path(now, root=str(root),
                                           audit_dir_path=str(audit)))
    assert payload["counts_ledger"] == leg

    # 关：无 counts_ledger 键且旧键值不变
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", False)
    root2 = tmp_path / "proj2"
    audit2 = tmp_path / "audit2"
    ret2 = APP.persist_pool(
        {"issues": [_issue("pkg/a.py", "m_a", 1, "dead_code", "high")]},
        root=str(root2), audit_dir_path=str(audit2), now=now)
    assert ret2["state"] == "ok"
    assert "counts_ledger" not in ret2
    assert ret2["total"] == 1 and ret2["added"] == 1 and ret2["updated"] == 0
    payload2 = _read_json(APP.snapshot_path(now, root=str(root2),
                                            audit_dir_path=str(audit2)))
    assert "counts_ledger" not in payload2
    assert set(payload2) == {"schema", "snapshot_day", "generated_at",
                             "criteria_version", "code_version", "day",
                             "proc_gen", "prev_state", "entries"} or \
        "counts_ledger" not in payload2


# ============================================================ T6 D2 日志口径
def test_t6_ledger_logs(tmp_path, monkeypatch, caplog):
    import nucleus.alert_dedup as AD
    monkeypatch.setattr(AD, "should_warn_content", lambda *a, **k: (True, 0))
    _gate_absent(monkeypatch)
    monkeypatch.setattr(config, "M49482_POOL_EVIDENCE_HASH", False)
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)
    now = 1800000000.0
    caplog.clear()
    with caplog.at_level(logging.INFO):
        APP.persist_pool(
            {"issues": [_issue("pkg/a.py", "m_a", 1, "dead_code", "high")]},
            root=str(tmp_path / "r1"), audit_dir_path=str(tmp_path / "a1"),
            now=now)
    msgs = [r.getMessage() for r in caplog.records]
    persist = [m for m in msgs if m.startswith("[345池] persist:")]
    assert len(persist) == 1
    _p = persist[0]
    for _tok in ("raw_hits=", "new_keys=", "raw_matched=",
                 "added_after_cap=", "dropped_low="):
        assert _tok in _p, _p
    assert "updated=" not in _p and " new=" not in _p, _p
    four = [m for m in msgs if m.startswith("[345池] 四本账:")]
    assert len(four) == 1, msgs
    for _label in ("本轮原始=", "原始命中=", "去重新增=", "净新增留存=",
                   "低危未收录=", "落盘存量=", "路由原始=", "路由存量="):
        assert _label in four[0], four[0]

    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", False)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        APP.persist_pool(
            {"issues": [_issue("pkg/a.py", "m_a", 1, "dead_code", "high")]},
            root=str(tmp_path / "r2"), audit_dir_path=str(tmp_path / "a2"),
            now=now)
    msgs2 = [r.getMessage() for r in caplog.records]
    old_persist = [m for m in msgs2 if m.startswith("[345池] persist:")]
    assert len(old_persist) == 1
    assert old_persist[0].startswith(
        "[345池] persist: total=1 new=1 updated=0 pruned=0 stale=0 "
        "sev_invalid=0 file=audit_")
    assert not any(m.startswith("[345池] 四本账:") for m in msgs2)
    assert not any("[493.484][证据覆盖]" in m for m in msgs2)


# ============================================================ T7 D2 通道覆盖/日志
class _EmptyReg:
    def list_probes(self):
        return []


class _FakeSched:
    def submit_parallel(self, tasks):
        return [t() for t in tasks]


def _fake_insp(meta=None):
    _o = types.SimpleNamespace(
        run_tool_checks=lambda: [],
        detect_code_issues=lambda: [],
    )
    if meta is not None:
        _o._m49482_tool_meta = meta
    return _o


def test_t7_channel_coverage_and_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(PR, "get_probe_registry", lambda: _EmptyReg())
    monkeypatch.setattr(PS, "get_parallel_scheduler", lambda: _FakeSched())
    monkeypatch.setattr(EA, "_m303_dump_per_item", lambda *a, **k: "")
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)
    issue_t = _issue("t.py", "", 1, "dead_code", "high")
    issue_r1 = _issue("r1.py", "", 2, "print_debug", "medium")
    issue_r2 = _issue("r2.py", "", 3, "print_debug", "low")
    llm_rep = {"status": "success", "reviewed": 1, "distilled": 1,
               "report": [{"file": "l.py", "line": 4, "type": "dead_code",
                           "severity": "high", "message": "llm"}]}
    meta_ok = {"state": "ok", "degraded_tools": [],
               "scan_domain": "incremental",
               "ruff_scope": {"domain": "explicit", "targets_count": 2}}
    insp = _fake_insp(meta_ok)
    monkeypatch.setattr(EA, "_tool_channel", lambda _i: [issue_t])
    monkeypatch.setattr(EA, "_rule_channel", lambda _i: [issue_r1, issue_r2])
    monkeypatch.setattr(EA, "_llm_channel", lambda _i: dict(llm_rep))

    report = EA.run_parallel_audit(insp, persist=False)
    cov = report["channel_coverage"]
    assert cov["tool"] == {"status": "ok", "count": 1, "degraded_tools": [],
                           "reason": "", "scan_domain": "incremental",
                           "ruff_scope": {"domain": "explicit",
                                          "targets_count": 2}}
    assert cov["rule"] == {"status": "ok", "count": 2, "reason": ""}
    assert cov["llm"] == {"status": "ok", "reviewed": 1, "distilled": 1,
                          "report_count": 1, "reason": ""}
    assert cov["channel_counts"] == {"tool": 1, "rule": 2, "llm": 1}
    assert cov["status"] == "ok"

    summary = EA.format_audit_summary(report, 3)
    base = (f"并行审查完成: 共{report['total_issues']}个问题 "
            f"(高{report['severity_counts']['high']}"
            f"/中{report['severity_counts']['medium']}"
            f"/低{report['severity_counts']['low']}) 并行度=3")
    assert summary.startswith(base)
    assert ("扫描域=incremental" in summary
            and "ruff范围=explicit(targets=2)" in summary
            and "通道计数=tool=1/rule=2/llm=1" in summary
            and "覆盖=ok" in summary)

    # 关：旧串逐字 + 报告无 channel_coverage
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", False)
    monkeypatch.setattr(EA, "_tool_channel", lambda _i: [issue_t])
    monkeypatch.setattr(EA, "_rule_channel", lambda _i: [issue_r1])
    monkeypatch.setattr(EA, "_llm_channel", lambda _i: dict(llm_rep))
    report_off = EA.run_parallel_audit(insp, persist=False)
    assert "channel_coverage" not in report_off
    base_off = (
        f"并行审查完成: 共{report_off['total_issues']}个问题 "
        f"(高{report_off['severity_counts']['high']}"
        f"/中{report_off['severity_counts']['medium']}"
        f"/低{report_off['severity_counts']['low']}) 并行度=3")
    assert EA.format_audit_summary(report_off, 3) == base_off


def test_t7_partial_error_and_degraded(monkeypatch):
    monkeypatch.setattr(PR, "get_probe_registry", lambda: _EmptyReg())
    monkeypatch.setattr(PS, "get_parallel_scheduler", lambda: _FakeSched())
    monkeypatch.setattr(EA, "_m303_dump_per_item", lambda *a, **k: "")
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)
    issue_t = _issue("t.py", "", 1, "dead_code", "high")
    meta_part = {"state": "ok", "degraded_tools": ["ruff"],
                 "scan_domain": "fixed",
                 "ruff_scope": {"domain": "config", "targets_count": 5}}
    insp = _fake_insp(meta_part)
    monkeypatch.setattr(EA, "_tool_channel", lambda _i: [issue_t])
    monkeypatch.setattr(EA, "_rule_channel",
                        lambda _i: (_ for _ in ()).throw(RuntimeError("rule boom")))
    monkeypatch.setattr(EA, "_llm_channel",
                        lambda _i: {"status": "error", "reviewed": 0,
                                    "distilled": 0, "report": []})
    report = EA.run_parallel_audit(insp, persist=False)
    cov = report["channel_coverage"]
    assert cov["tool"]["status"] == "partial"
    assert cov["tool"]["degraded_tools"] == ["ruff"]
    assert cov["tool"]["scan_domain"] == "fixed"
    assert cov["rule"]["status"] == "error"
    assert "RuntimeError" in cov["rule"]["reason"]
    assert cov["llm"]["status"] == "error"
    assert cov["status"] == "partial"

    monkeypatch.setattr(EA, "_llm_channel",
                        lambda _i: (_ for _ in ()).throw(ValueError("llm boom")))
    report_deg = EA.run_parallel_audit(None, persist=False)
    cov_deg = report_deg["channel_coverage"]
    assert cov_deg["tool"]["status"] == "skipped"
    assert cov_deg["rule"]["status"] == "skipped"
    assert cov_deg["llm"]["status"] == "error"
    assert cov_deg["status"] == "degraded"


def test_t7_registry_coverage(monkeypatch):
    issue_t = _issue("t.py", "", 1, "dead_code", "high")
    issue_r = _issue("r.py", "", 2, "print_debug", "medium")

    class _Reg:
        def list_probes(self):
            return [{"name": "p_tool", "enabled": True}]

        def run_all(self, insp):
            return [("p_tool", "tool", [issue_t]),
                    ("p_rule", "rule", [issue_r, dict(issue_r, file="r2.py")]),
                    ("p_llm", "llm", {"status": "success", "reviewed": 2,
                                      "distilled": 1, "report": [{"x": 1}]})]

    monkeypatch.setattr(PR, "get_probe_registry", lambda: _Reg())
    monkeypatch.setattr(EA, "_m303_dump_per_item", lambda *a, **k: "")
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)
    rep = EA.run_parallel_audit(_fake_insp(), persist=False)
    cov = rep["channel_coverage"]
    assert cov["mode"] == "registry"
    assert cov["channel_counts"] == {"tool": 1, "rule": 2, "llm": 1}
    assert cov["status"] == "ok"
    assert {c["name"] for c in cov["channels"]} == {"p_tool", "p_rule", "p_llm"}

    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", False)
    rep_off = EA.run_parallel_audit(_fake_insp(), persist=False)
    assert "channel_coverage" not in rep_off


def test_t7_self_inspector_tool_meta(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", True)

    def _mk():
        _ins = SI.SelfInspector.__new__(SI.SelfInspector)
        _ins._project_root = str(tmp_path)
        _ins._m342_read_soft_injuries = lambda: None
        return _ins

    class _Runner:
        def __init__(self, res=None, exc=None):
            self._res = res
            self._exc = exc

        def run_all_checks(self):
            if self._exc is not None:
                raise self._exc
            return self._res

    flags = {
        "compileall": {"degraded": False, "reason": "", "domain": "default",
                       "targets": []},
        "ruff": {"degraded": False, "reason": "", "domain": "explicit",
                 "targets": ["a.py", "b.py"]},
        "mypy": {"degraded": False, "reason": "", "domain": "default",
                 "targets": []},
        "bandit": {"degraded": False, "reason": "", "domain": "default",
                   "targets": []},
    }
    res = {"compileall": [], "ruff": [_issue("a.py", "", 1, "dead_code", "low")],
           "mypy": [], "bandit": [], "tool_flags": flags}
    monkeypatch.setattr(TR, "get_tooling_runner", lambda _r: _Runner(res=res))
    ins = _mk()
    out = ins.run_tool_checks()
    assert len(out) == 1 and out[0]["organ"] == "a"
    meta = ins._m49482_tool_meta
    assert meta["scan_domain"] == "incremental"
    assert meta["ruff_scope"] == {"domain": "explicit", "targets_count": 2}
    assert meta["degraded_tools"] == []

    flags2 = {k: dict(v) for k, v in flags.items()}
    flags2["ruff"]["domain"] = "config"
    flags2["ruff"]["targets"] = ["a.py"]
    flags2["mypy"]["degraded"] = True
    flags2["mypy"]["reason"] = "timeout"
    del flags2["bandit"]
    res2 = {"compileall": [], "ruff": [], "mypy": [], "bandit": [],
            "tool_flags": flags2}
    monkeypatch.setattr(TR, "get_tooling_runner", lambda _r: _Runner(res=res2))
    ins2 = _mk()
    ins2.run_tool_checks()
    meta2 = ins2._m49482_tool_meta
    assert meta2["scan_domain"] == "fixed"
    assert meta2["ruff_scope"] == {"domain": "config", "targets_count": 1}
    assert "mypy" in meta2["degraded_tools"]
    assert "bandit" in meta2["degraded_tools"]

    monkeypatch.setattr(
        TR, "get_tooling_runner",
        lambda _r: _Runner(exc=RuntimeError("tool down")))
    ins3 = _mk()
    assert ins3.run_tool_checks() == []
    meta3 = ins3._m49482_tool_meta
    assert meta3["state"] == "error"
    assert "RuntimeError" in meta3["error"] and "tool down" in meta3["error"]
    assert meta3["degraded_tools"] == ["compileall", "ruff", "mypy", "bandit"]
    assert meta3["scan_domain"] == "fixed"
    assert meta3["ruff_scope"] == {"domain": "unavailable", "targets_count": 0}

    monkeypatch.setattr(config, "M49482_POOL_COUNTS_LEDGER", False)
    monkeypatch.setattr(TR, "get_tooling_runner", lambda _r: _Runner(res=res))
    ins4 = _mk()
    ins4.run_tool_checks()
    assert not hasattr(ins4, "_m49482_tool_meta")


def test_t7_pulsecortex_uses_formatter():
    p = os.path.join(ROOT, "organs", "brain", "PulseCortex.py")
    with open(p, encoding="utf-8") as _f:
        src = _f.read()
    assert "format_audit_summary(_report" in src
    assert "并行审查完成: 共" not in src


# ============================================================ T8 D3 关旧行为
def test_t8_d3_off_old_behavior(tmp_path, monkeypatch):
    p = tmp_path / "c.jsonl"
    _write(p, json.dumps({"id": "A", "desc": "old"}, ensure_ascii=False) + "\n")
    res = AC._append_jsonl_dedup(str(p), [{"id": "A", "desc": "new"},
                                         {"id": "B", "desc": "b"}])
    assert res["ok"] is True and res["appended"] == 1 and res["skipped"] == 1
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()
            if x.strip()]
    assert rows == [{"id": "A", "desc": "old"}, {"id": "B", "desc": "b"}]

    sig = inspect.signature(AC._route_patch_candidate)
    assert "rejudge" in sig.parameters
    assert sig.parameters["rejudge"].default is False
    iso = tmp_path / "iso"
    (iso / "tmp").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (calls.append(patch), True)[1])
    ent = {"dedup_key": "k1", "file": "m.py", "method": "fn",
           "issue_type": "silent_exception", "severity": "medium",
           "desc": "d", "original_code": "def fn(self):\n    return 1\n",
           "modified_code": "def fn(self):\n    return 2\n"}
    rec = AC._route_patch_candidate(ent, str(iso), 100.0,
                                    pending_path=str(iso / "tmp" / "p.json"))
    assert rec["approval_written"] is True
    assert rec["approval_patch_id"] == "pool_k1"
    assert "rejudge_only" not in rec
    assert len(calls) == 1

    monkeypatch.setattr(config, "M49482_CANDIDATE_REJUDGE", False)
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    now = 1800000000.0
    e = {"dedup_key": "opt1", "id": "opt1", "file": "a.py", "method": "m",
         "issue_type": "reflection", "severity": "medium",
         "status": APP.STATUS_OPEN, "first_seen_ts": now - 10.0}
    snap = APP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    _write(snap, json.dumps({"schema": APP.SCHEMA,
                             "snapshot_day": APP.day_stamp(now),
                             "generated_at": now, "entries": [e]},
                            ensure_ascii=False))
    r = AC.consume_pool(limit=5, root=str(root), audit_dir_path=str(audit),
                        now=now, enable=True)
    assert r["state"] == "ok" and r["consumed"] == 1
    assert "rejudged" not in r


# ============================================================ T9 D3 upsert
def test_t9_d3_upsert_semantics(tmp_path, monkeypatch):
    d = tmp_path / "routes"
    d.mkdir()
    path = d / "patch_candidates.jsonl"
    _write(path, "\n".join([
        json.dumps({"id": "keep1", "desc": "old_keep",
                    "approval_written": True, "requires": ["x"]},
                   ensure_ascii=False),
        json.dumps({"id": "rj1", "desc": "old", "requires": ["original_code"],
                    "approval_written": False,
                    "calibration": {"action": "candidate_only"},
                    "calibration_blocked": True, "first_seen_at": 100.0,
                    "consumed_at": 100.0, "last_seen_at": 100.0,
                    "rejudge_count": 2}, ensure_ascii=False),
        json.dumps({"id": "prot2", "desc": "old_prot",
                    "approval_patch_id": "pool_prot2", "requires": ["x"]},
                   ensure_ascii=False),
        json.dumps({"id": "err1", "desc": "old_err",
                    "approval_written": False,
                    "approval_patch_id": "pool_err1",
                    "approval_error": "x"}, ensure_ascii=False),
    ]) + "\n")
    before = path.read_text(encoding="utf-8").splitlines()
    records = [
        {"id": "new1", "desc": "brand_new", "state": "candidate_pending_approval"},
        {"id": "rj1", "desc": "new_desc", "requires": [],
         "approval_written": False, "calibration": {"action": "keep"},
         "consumed_at": 999.0},
        {"id": "keep1", "desc": "hacked", "approval_written": True},
        {"id": "prot2", "desc": "hacked2"},
        {"id": "err1", "desc": "new_err", "requires": [],
         "approval_written": False},
    ]
    res = AC._m49482_upsert_patch_candidates(str(path), records, 200.0)
    assert res["ok"] is True
    assert res["appended"] == 1 and res["updated"] == 2 and res["skipped"] == 2
    after = path.read_text(encoding="utf-8").splitlines()
    assert len(after) == 5
    assert after[0] == before[0]
    assert after[2] == before[2]
    rj = json.loads(after[1])
    assert rj["first_seen_at"] == 100.0
    assert rj["consumed_at"] == 100.0
    assert rj["last_seen_at"] == 200.0
    assert rj["rejudged"] is True
    assert rj["rejudge_count"] == 3
    assert rj["rejudged_at"] == 200.0
    assert rj["requires"] == []
    assert rj["approval_written"] is False
    assert rj["calibration"] == {"action": "keep"}
    assert rj["desc"] == "new_desc"
    assert "calibration_blocked" not in rj
    err = json.loads(after[3])
    assert err["rejudged"] is True and err["rejudge_count"] == 1
    assert err["desc"] == "new_err" and err["requires"] == []
    new = json.loads(after[4])
    assert new["first_seen_at"] == 200.0
    assert new["consumed_at"] == 200.0
    assert new["last_seen_at"] == 200.0
    assert new["rejudged"] is False and new["rejudge_count"] == 0

    replace_calls = []
    orig_replace = AC.os.replace
    monkeypatch.setattr(AC.os, "replace",
                        lambda *a, **k: (replace_calls.append(a),
                                         orig_replace(*a, **k))[1])
    res_noop = AC._m49482_upsert_patch_candidates(
        str(path), [{"id": "keep1", "desc": "x"}, {"id": "prot2", "desc": "y"}],
        250.0)
    assert res_noop["ok"] is True
    assert res_noop["appended"] == 0 and res_noop["updated"] == 0
    assert res_noop["skipped"] == 2
    assert replace_calls == []
    res_empty = AC._m49482_upsert_patch_candidates(str(path), [], 260.0)
    assert res_empty["ok"] is True and replace_calls == []
    assert path.read_text(encoding="utf-8").splitlines() == after

    res2 = AC._m49482_upsert_patch_candidates(
        str(path), [{"id": "rj1", "desc": "again", "requires": [],
                     "approval_written": False}], 300.0)
    assert res2["updated"] == 1 and res2["appended"] == 0
    rows2 = path.read_text(encoding="utf-8").splitlines()
    assert len(rows2) == 5
    rj2 = json.loads(rows2[1])
    assert rj2["rejudge_count"] == 4 and rj2["last_seen_at"] == 300.0
    assert rj2["first_seen_at"] == 100.0 and rj2["consumed_at"] == 100.0

    before_fail = path.read_bytes()
    monkeypatch.setattr(AC.os, "replace",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    res_fail = AC._m49482_upsert_patch_candidates(
        str(path), [{"id": "new2", "desc": "x"}], 400.0)
    assert res_fail["ok"] is False
    assert path.read_bytes() == before_fail
    assert not os.path.exists(str(path) + ".tmp")
    assert sorted(os.listdir(str(d))) == ["patch_candidates.jsonl"]


def test_t9_rejudge_route_redlines(tmp_path, monkeypatch):
    iso = tmp_path / "iso"
    (iso / "tmp").mkdir(parents=True)
    pm_calls = []
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (pm_calls.append(patch), True)[1])
    base = {"dedup_key": "k_missing", "file": "m.py", "method": "fn",
            "issue_type": "silent_exception", "severity": "medium",
            "desc": "d", "original_code": "", "modified_code": ""}
    rec = AC._route_patch_candidate(base, str(iso), 1.0,
                                    pending_path=str(iso / "tmp" / "p.json"),
                                    rejudge=True)
    assert rec["requires"] == ["original_code", "modified_code"]
    assert rec["approval_written"] is False
    assert rec["rejudge_only"] is True
    assert pm_calls == []

    full = dict(base, dedup_key="k_full",
                original_code="def fn(self):\n    return 1\n",
                modified_code="def fn(self):\n    return 2\n")
    rec2 = AC._route_patch_candidate(full, str(iso), 1.0,
                                     pending_path=str(iso / "tmp" / "p.json"),
                                     rejudge=True)
    assert rec2["requires"] == []
    assert rec2["approval_written"] is False
    assert rec2["rejudge_only"] is True
    assert pm_calls == []

    calib = iso / "tmp" / "calib.jsonl"
    _write(calib, json.dumps({"key": "k", "action": "candidate_only",
                              "rate": 0.3158}) + "\n")
    monkeypatch.setenv("PULSE_DEATH_CALIB_LEDGER", str(calib))
    death = dict(full, dedup_key="k_death", issue_type="dead_code")
    rec3 = AC._route_patch_candidate(death, str(iso), 1.0,
                                     pending_path=str(iso / "tmp" / "p.json"),
                                     rejudge=True)
    assert rec3["requires"] == ["calibration_passed"]
    assert rec3["approval_written"] is False
    assert rec3["calibration_blocked"] is True
    assert rec3["rejudge_only"] is True
    assert pm_calls == []


# ============================================================ T10 D3 重判审批红线
def _hash_file(path):
    with open(str(path), "rb") as _f:
        return hashlib.sha256(_f.read()).hexdigest()


def _tree_snapshot(base):
    out = {}
    for _root, _dirs, _files in os.walk(str(base)):
        for _fn in sorted(_files):
            _p = os.path.join(_root, _fn)
            st = os.stat(_p)
            out[os.path.relpath(_p, str(base))] = (_hash_file(_p),
                                                   st.st_mtime_ns)
        for _d in sorted(_dirs):
            out[os.path.relpath(os.path.join(_root, _d), str(base)) + "/"] = None
    return out


def _candidate_entry(now, key="k1", f="pkg/a.py", m="foo"):
    return {
        "dedup_key": key, "id": key, "file": f, "method": m, "line": 10,
        "issue_type": "silent_exception", "severity": "medium",
        "status": APP.STATUS_OPEN, "desc": "candidate",
        "original_code": "def foo():\n    return 1\n",
        "modified_code": "def foo():\n    return 2\n",
        "first_seen_ts": now - 100.0,
    }


def test_t10_rejudge_never_writes_approval(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49482_CANDIDATE_REJUDGE", True)
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    (root / "tmp").mkdir(parents=True)
    (root / "data" / "patches").mkdir(parents=True)
    prod_sentinel = root / "data" / "patches" / "pending_patches.json"
    _write(prod_sentinel, '{"sentinel": true}\n')
    inj_sentinel = root / "tmp" / "pending_patches.json"
    _write(inj_sentinel, "[]\n")
    data_before = _tree_snapshot(root / "data")
    tmp_before = _tree_snapshot(root / "tmp")
    now = 1800000000.0
    snap = APP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    _write(snap, json.dumps({"schema": APP.SCHEMA,
                             "snapshot_day": APP.day_stamp(now),
                             "generated_at": now,
                             "entries": [_candidate_entry(now)]},
                            ensure_ascii=False))
    pc_path = audit / "routes" / "patch_candidates.jsonl"
    _write(pc_path, json.dumps({
        "id": "k1", "desc": "old_candidate", "approval_written": False,
        "first_seen_at": 111.0, "consumed_at": 111.0,
        "rejudge_count": 0, "requires": ["original_code", "modified_code"],
    }, ensure_ascii=False) + "\n")
    pm_calls = []
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (pm_calls.append(patch), True)[1])
    r = AC.consume_pool(limit=5, root=str(root), audit_dir_path=str(audit),
                        now=now, enable=True,
                        pending_path=str(root / "tmp" / "pending_patches.json"))
    assert r["state"] == "ok" and r["consumed"] == 1 and r["claimed"] == 1
    assert r.get("rejudged") == {"patch_candidates": 1}
    assert r["skipped"]["patch_candidates"] == 0
    assert r["appended"]["patch_candidates"] == 0
    assert pm_calls == []
    rows = [json.loads(x) for x in pc_path.read_text(encoding="utf-8").splitlines()
            if x.strip()]
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "k1"
    assert row["rejudge_only"] is True
    assert row["approval_written"] is False
    assert row["requires"] == []
    assert row["rejudged"] is True and row["rejudge_count"] == 1
    assert row["first_seen_at"] == 111.0 and row["consumed_at"] == 111.0
    assert row["last_seen_at"] == now
    assert row["original_code"] and row["modified_code"]
    assert _tree_snapshot(root / "data") == data_before
    assert _tree_snapshot(root / "tmp") == tmp_before

    # 新 id 首次候选路径仍可用
    root2 = tmp_path / "proj2"
    audit2 = tmp_path / "audit2"
    (root2 / "tmp").mkdir(parents=True)
    (root2 / "data" / "patches").mkdir(parents=True)
    sentinel2 = root2 / "data" / "patches" / "pending_patches.json"
    _write(sentinel2, '{"sentinel": 2}\n')
    before2 = _tree_snapshot(root2 / "data")
    sha2_before = _hash_file(sentinel2)
    mt2_before = os.stat(str(sentinel2)).st_mtime_ns
    now2 = 1800000100.0
    snap2 = APP.snapshot_path(now2, root=str(root2), audit_dir_path=str(audit2))
    _write(snap2, json.dumps({"schema": APP.SCHEMA,
                              "snapshot_day": APP.day_stamp(now2),
                              "generated_at": now2,
                              "entries": [_candidate_entry(now2, key="k_new",
                                                           m="bar")]},
                             ensure_ascii=False))
    patched = []

    def _spy(self, patch):
        patched.append(dict(patch))
        return True

    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch", _spy)
    r2 = AC.consume_pool(limit=5, root=str(root2), audit_dir_path=str(audit2),
                         now=now2, enable=True,
                         pending_path=str(root2 / "tmp" / "pending_patches.json"))
    assert r2["state"] == "ok" and r2["claimed"] == 1
    assert r2.get("rejudged") == {"patch_candidates": 0}
    assert len(patched) == 1
    rows2 = [json.loads(x) for x in
             (audit2 / "routes" / "patch_candidates.jsonl")
             .read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(rows2) == 1
    assert rows2[0]["id"] == "k_new"
    assert rows2[0]["rejudged"] is False and rows2[0]["rejudge_count"] == 0
    assert rows2[0]["approval_written"] is True
    assert rows2[0]["approval_patch_id"] == "pool_k_new"
    assert "rejudge_only" not in rows2[0]
    assert sorted(os.listdir(str(root2 / "data" / "patches"))) == [
        "pending_patches.json"]
    assert _hash_file(sentinel2) == sha2_before
    assert os.stat(str(sentinel2)).st_mtime_ns == mt2_before


# ============================================================ T11 D5 刷新与节流
def _iso_ts(y, mo, d, h=0, mi=0, s=0):
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


def _iso_str(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def test_t11_dict_refresh_and_throttle(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    path = root / "data" / "contracts" / "event_dictionary.json"
    base_ts = _iso_ts(2027, 1, 1, 0, 0, 0)
    old_gen = _iso_str(base_ts - 2 * 86400)
    _write(path, json.dumps({"generated_at": old_gen, "old": True},
                            ensure_ascii=False))
    monkeypatch.setattr(config, "M49482_L2A_DICT_AUTOREFRESH", True)
    build_calls = []

    def _fake_build(r):
        build_calls.append(r)
        return {"generated_at": "1999-01-01T00:00:00",
                "events": {"ev.one": {"consumers": ["C"]}},
                "never_emitted_breakdown": {"orphan_consumer": ["ev.one"]},
                "marker": "built"}

    monkeypatch.setattr(EL, "build_dictionary", _fake_build, raising=False)
    res = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert res["action"] == "refreshed"
    assert res["path"] == str(path)
    assert res["generated_at"] == _iso_str(base_ts)
    assert len(build_calls) == 1
    doc = _read_json(path)
    assert doc["marker"] == "built"
    assert doc["generated_at"] == _iso_str(base_ts)
    leftovers = [n for n in os.listdir(str(path.parent)) if n != "event_dictionary.json"]
    assert leftovers == []
    bytes_after_refresh = path.read_bytes()

    fresh = EL.m49482_maybe_autorefresh_event_dictionary(str(root),
                                                         now=base_ts + 3600)
    assert fresh["action"] == "fresh"
    assert len(build_calls) == 1
    assert path.read_bytes() == bytes_after_refresh
    assert abs(fresh["age_s"] - 3600) <= 1.0

    again = EL.m49482_maybe_autorefresh_event_dictionary(str(root),
                                                         now=base_ts + 90000)
    assert again["action"] == "refreshed"
    assert len(build_calls) == 2
    assert _read_json(path)["generated_at"] == _iso_str(base_ts + 90000)

    # 边界：86399 fresh，86400 刷新
    _write(path, json.dumps({"generated_at": _iso_str(base_ts - 86399),
                             "old": True}, ensure_ascii=False))
    n_before = len(build_calls)
    edge = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert edge["action"] == "fresh" and len(build_calls) == n_before
    _write(path, json.dumps({"generated_at": _iso_str(base_ts - 86400),
                             "old": True}, ensure_ascii=False))
    edge2 = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert edge2["action"] == "refreshed" and len(build_calls) == n_before + 1

    # 关：不碰文件
    monkeypatch.setattr(config, "M49482_L2A_DICT_AUTOREFRESH", False)
    _write(path, json.dumps({"generated_at": _iso_str(base_ts - 500000),
                             "old": True}, ensure_ascii=False))
    st_before = os.stat(str(path)).st_mtime_ns
    raw_before = path.read_bytes()
    off = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert off == {"action": "skipped_off"}
    assert path.read_bytes() == raw_before
    assert os.stat(str(path)).st_mtime_ns == st_before
    assert len(build_calls) == n_before + 1


# ============================================================ T12 D5 失败与 L2-A 接线
class _FakeInspectorL2:
    def __init__(self, index):
        self._index = index

    def _lookup_class_in_project(self, class_name: str):
        return self._index.get(class_name)


def test_t12_refresh_failure_and_l2a_wiring(tmp_path, monkeypatch):
    import nucleus.self_inspector as _si
    root = tmp_path / "proj"
    path = root / "data" / "contracts" / "event_dictionary.json"
    base_ts = _iso_ts(2027, 1, 1, 0, 0, 0)
    old_gen = _iso_str(base_ts - 10 * 86400)
    old_doc = {"generated_at": old_gen,
               "events": {"ev.orphan": {"consumers": ["PatchManager"]}},
               "never_emitted_breakdown": {"orphan_consumer": ["ev.orphan"]}}
    _write(path, json.dumps(old_doc, ensure_ascii=False))
    before_bytes = path.read_bytes()
    monkeypatch.setattr(config, "M49482_L2A_DICT_AUTOREFRESH", True)

    def _boom(_r):
        raise RuntimeError("build boom")

    monkeypatch.setattr(EL, "build_dictionary", _boom, raising=False)
    res = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert res["action"] == "failed"
    assert "RuntimeError" in res["reason"] and "build boom" in res["reason"]
    assert path.read_bytes() == before_bytes
    assert [n for n in os.listdir(str(path.parent)) if n != "event_dictionary.json"] == []

    monkeypatch.setattr(EL, "build_dictionary", lambda _r: ["not", "dict"],
                        raising=False)
    res2 = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert res2["action"] == "failed"
    assert path.read_bytes() == before_bytes

    # L2-A 接线：开 + 刷新成功 ⇒ 产出；仍按六要素/白名单/上限
    prod_dict = os.path.join(ROOT, "data", "contracts", "event_dictionary.json")
    prod_stat_before = (os.path.exists(prod_dict),
                        os.stat(prod_dict).st_mtime_ns if os.path.exists(prod_dict) else None)
    monkeypatch.setattr(EL, "m49482_l2a_root", lambda: str(root))

    class _FakeSI:
        def __init__(self):
            self._lookup_class_in_project = lambda _c: {
                "file_path": "nucleus/reasoning/PatchManager.py",
                "methods": [{"name": "get_resonance_conditions",
                             "line_number": 4639}]}

    monkeypatch.setattr(_si, "get_self_inspector", lambda: _FakeSI())
    now_iso = _iso_str(time.time())

    def _build_ok(_r):
        return {"generated_at": now_iso,
                "events": {"ev.orphan": {"consumers": ["PatchManager"]},
                           "ev.two": {"consumers": ["PatchManager"]},
                           "time.tick": {"consumers": ["TimeCore"]},
                           "system.health": {"consumers": ["SysMgr"]}},
                "never_emitted_breakdown": {
                    "orphan_consumer": ["ev.orphan", "ev.two",
                                        "time.tick", "system.health"]}}

    monkeypatch.setattr(EL, "build_dictionary", _build_ok, raising=False)
    loop = object.__new__(EL.EvolutionLoop)
    out = EL.EvolutionLoop._discover_l2_protocol_issues(loop, max_issues=1)
    assert len(out) == 1
    item = out[0]
    for _k in ("file", "method", "type", "description", "severity", "evidence"):
        assert item.get(_k), _k
    assert item["type"] == "l2_orphan_consumer"
    assert item["severity"] == "medium"
    assert item["file"] == "nucleus/reasoning/PatchManager.py"
    assert item["method"] == "get_resonance_conditions"
    assert item["line"] == 4639
    assert item["evidence"]["event"] in ("ev.orphan", "ev.two")
    assert item["evidence"]["generated_at"] == now_iso

    out_all = EL.EvolutionLoop._discover_l2_protocol_issues(loop, max_issues=10)
    assert len(out_all) == 2
    assert {x["evidence"]["event"] for x in out_all} == {"ev.orphan", "ev.two"}

    # 刷新失败 + 旧字典过期 >7 天 ⇒ 旧 7 天闸跳过返回空
    _write(path, json.dumps(old_doc, ensure_ascii=False))
    monkeypatch.setattr(EL, "build_dictionary", _boom, raising=False)
    out_fail = EL.EvolutionLoop._discover_l2_protocol_issues(loop, max_issues=10)
    assert out_fail == []

    # 关时旧路径不调 helper（helper 若被叫就炸）
    monkeypatch.setattr(config, "M49482_L2A_DICT_AUTOREFRESH", False)
    _write(path, json.dumps({"generated_at": now_iso,
                             "events": old_doc["events"],
                             "never_emitted_breakdown":
                                 old_doc["never_emitted_breakdown"]},
                            ensure_ascii=False))

    def _must_not_call(*a, **k):
        raise AssertionError("helper must not be called when flag off")

    monkeypatch.setattr(EL, "m49482_maybe_autorefresh_event_dictionary",
                        _must_not_call)
    out_off = EL.EvolutionLoop._discover_l2_protocol_issues(loop, max_issues=10)
    assert len(out_off) == 1

    prod_stat_after = (os.path.exists(prod_dict),
                       os.stat(prod_dict).st_mtime_ns if os.path.exists(prod_dict) else None)
    assert prod_stat_after == prod_stat_before


def test_t12b_refresh_wrapper_reuses_m402_builder(tmp_path, monkeypatch):
    import tools.m402_build_event_dictionary as M402

    root = tmp_path / "proj"
    path = root / "data" / "contracts" / "event_dictionary.json"
    base_ts = _iso_ts(2027, 1, 1, 0, 0, 0)
    _write(path, json.dumps({"generated_at": _iso_str(base_ts - 90000),
                             "old": True}, ensure_ascii=False))
    monkeypatch.setattr(config, "M49482_L2A_DICT_AUTOREFRESH", True)
    monkeypatch.delattr(EL, "build_dictionary", raising=False)
    called = []

    def _fake_build(r):
        called.append(r)
        return {"generated_at": "1999-01-01T00:00:00", "events": {},
                "never_emitted_breakdown": {"orphan_consumer": []},
                "marker": "wrapper"}

    monkeypatch.setattr(M402, "build_dictionary", _fake_build)
    res = EL.m49482_maybe_autorefresh_event_dictionary(str(root), now=base_ts)
    assert res["action"] == "refreshed"
    assert len(called) == 1 and called[0] == str(root)
    doc = _read_json(path)
    assert doc["marker"] == "wrapper"
    assert doc["generated_at"] == _iso_str(base_ts)


# ============================================================ T13 D4 只读工具
def _pending_fixture():
    return [
        {"id": "p_rule_1", "file": "a.py", "method": "m1",
         "status": "verified", "source": "rule", "risk_level": "低",
         "original_code": "x", "modified_code": "y",
         "requires_confirmation": False},
        {"id": "p_llm_2", "file": "b.py", "method": "m2",
         "status": "verified", "source": "llm", "risk_level": "中"},
        {"id": "p_rule_3", "file": "c.py", "method": "m3",
         "status": "verified", "source": "rule", "risk_level": "低",
         "approved": False},
        {"id": "p_pending_4", "file": "d.py", "method": "m4",
         "status": "pending", "source": "rule", "risk_level": "高",
         "original_code": "", "modified_code": ""},
        {"id": "p_human_5", "file": "e.py", "method": "m5",
         "status": "approved", "source": "rule", "risk_level": "低",
         "approved": True, "approved_source": "human"},
        {"id": "p_auto_6", "file": "f.py", "method": "m6",
         "status": "approved", "source": "llm", "risk_level": "高",
         "approved": True, "approved_source": "auto", "auto_approved": True},
    ]


def test_t13_pending_report_readonly(tmp_path, capsys, monkeypatch):
    mod = importlib.import_module("tools.m49482_pending_report")
    root = tmp_path / "proj"
    pfile = root / "data" / "patches" / "pending_patches.json"
    _write(pfile, json.dumps(_pending_fixture(), ensure_ascii=False, indent=1))
    before = _tree_snapshot(root)
    sha_before = _hash_file(pfile)
    mtime_before = os.stat(str(pfile)).st_mtime_ns

    rc = mod.main(["--root", str(root), "--json"])
    out = capsys.readouterr().out
    assert rc == 0
    rep = json.loads(out)
    assert rep["state"] == "ok" and rep["read_only"] is True
    assert rep["path"] == str(pfile)
    assert rep["summary"]["total"] == 6
    assert rep["summary"]["by_status"] == {"verified": 3, "pending": 1,
                                           "approved": 2}
    assert rep["summary"]["by_verdict"] == {
        "manual_approval_required": 3, "pending_verification": 1,
        "approved_by_human": 1, "invalid_approval": 1}
    assert rep["summary"]["auto_approve_allowed"] == 0
    by_id = {it["id"]: it for it in rep["items"]}
    assert len(by_id) == 6
    for it in rep["items"]:
        assert it["auto_approve_allowed"] is False
    r1 = by_id["p_rule_1"]
    assert r1["verdict"] == "manual_approval_required"
    assert r1["approved_field_present"] is False
    assert r1["approved"] is False and r1["approved_source"] == ""
    assert r1["requires_confirmation"] is False
    assert "approved" in r1["what_is_missing"]
    assert "human_signer" in r1["what_is_missing"]
    assert "awaiting_human_approval" in r1["blocked_by"]
    assert "source_llm_hard_redline" not in r1["blocked_by"]
    llm = by_id["p_llm_2"]
    assert llm["verdict"] == "manual_approval_required"
    assert "source_llm_hard_redline" in llm["blocked_by"]
    assert "硬红线" in llm["note"] and "绝不自动批" in llm["note"]
    r3 = by_id["p_rule_3"]
    assert r3["verdict"] == "manual_approval_required"
    assert r3["approved_field_present"] is True and r3["approved"] is False
    p4 = by_id["p_pending_4"]
    assert p4["verdict"] == "pending_verification"
    for _m in ("original_code", "modified_code", "runtime_verification",
               "human_approval"):
        assert _m in p4["what_is_missing"], _m
    for _b in ("status_pending", "risk_high", "awaiting_human_approval"):
        assert _b in p4["blocked_by"], _b
    h5 = by_id["p_human_5"]
    assert h5["verdict"] == "approved_by_human"
    assert h5["approved"] is True and h5["approved_source"] == "human"
    a6 = by_id["p_auto_6"]
    assert a6["verdict"] == "invalid_approval"
    assert "invalid_approval_fail_closed" in a6["blocked_by"]
    assert "human_only_approval" in a6["what_is_missing"]

    rc_h = mod.main(["--root", str(root)])
    human = capsys.readouterr().out
    assert rc_h == 0
    for _id in by_id:
        assert _id in human
    assert "只读边界" in human
    assert "汇总" in human and "缺什么" in human and "谁拦的" in human

    assert _hash_file(pfile) == sha_before
    assert os.stat(str(pfile)).st_mtime_ns == mtime_before
    assert _tree_snapshot(root) == before

    # 缺失文件 ⇒ unavailable + 退出码 2 + 无 traceback
    root_missing = tmp_path / "missing_proj"
    root_missing.mkdir()
    rc_m = mod.main(["--root", str(root_missing), "--json"])
    out_m = capsys.readouterr().out
    assert rc_m == 2
    rep_m = json.loads(out_m)
    assert rep_m["state"] == "unavailable"
    assert rep_m["read_only"] is True
    assert rep_m["reason"] == "file_not_found"
    assert "Traceback" not in out_m
    assert list(root_missing.iterdir()) == []

    # 损坏 JSON ⇒ unavailable + 退出码 2
    root_bad = tmp_path / "bad_proj"
    bad_file = root_bad / "data" / "patches" / "pending_patches.json"
    _write(bad_file, "{not json")
    bad_before = _hash_file(bad_file)
    rc_b = mod.main(["--root", str(root_bad), "--json"])
    out_b = capsys.readouterr().out
    assert rc_b == 2
    rep_b = json.loads(out_b)
    assert rep_b["state"] == "unavailable"
    assert "Traceback" not in out_b
    assert _hash_file(bad_file) == bad_before
    rc_bh = mod.main(["--root", str(root_bad)])
    out_bh = capsys.readouterr().out
    assert rc_bh == 2 and "Traceback" not in out_bh and "只读边界" in out_bh

    # 模块源码：只读/无写盘/无审批 API
    src_path = os.path.join(ROOT, "tools", "m49482_pending_report.py")
    with open(src_path, encoding="utf-8") as _f:
        src = _f.read()
    tree = ast.parse(src)
    allowed_imports = {"__future__", "argparse", "json", "os", "sys", "nucleus"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed_imports, alias.name
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] in allowed_imports, node.module
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (
                fn.attr if isinstance(fn, ast.Attribute) else "")
            assert name not in {
                "remove", "unlink", "rmdir", "removedirs", "makedirs", "mkdir",
                "rename", "replace", "write", "writelines", "dump",
                "save_pending_patch", "apply_patch", "approve", "apply",
                "append_patch", "dump_json", "write_json", "touch",
            }, name
            if name == "open":
                assert len(node.args) <= 1, "open 只允许单参数只读"
                for kw in node.keywords:
                    assert kw.arg != "mode", "open 不得传 mode"

    # import 无写副作用（子进程隔离 cwd）
    cwd = tmp_path / "import_cwd"
    cwd.mkdir()
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cp = subprocess.run([sys.executable, "-c",
                         "import tools.m49482_pending_report"],
                        cwd=str(cwd), env=env, capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr
    assert list(cwd.iterdir()) == []


# ============================================================ T14 编译
def test_t14_dual_interpreter_py_compile(tmp_path):
    files = [
        "config.py",
        "nucleus/audit_problem_pool.py",
        "nucleus/exploration_audit.py",
        "nucleus/self_inspector.py",
        "organs/brain/PulseCortex.py",
        "nucleus/evolution/EvolutionLoop.py",
        "nucleus/audit_problem_pool_consumer.py",
        "tools/m49482_pending_report.py",
        "tools/m49482_event_dictionary_refresh.py",
        "tests/test_m49484_truth_foundation2.py",
    ]
    py312 = r"D:\Program Files\Python312\python.exe"
    assert os.path.isfile(py312), "Python312 解释器缺失"
    env = dict(os.environ)
    env["PYTHONPYCACHEPREFIX"] = str(tmp_path / "pycache")
    exes = list(dict.fromkeys([sys.executable, py312]))
    for exe in exes:
        for rel in files:
            full = os.path.join(ROOT, rel)
            assert os.path.isfile(full), full
            cp = subprocess.run([exe, "-m", "py_compile", full],
                                env=env, capture_output=True, text=True)
            assert cp.returncode == 0, f"{exe} {rel}: {cp.stderr}"


# ============================================================ T15 隔离
def test_t15_default_off_smoke_and_isolation(tmp_path, monkeypatch):
    for _n in ("M49482_POOL_EVIDENCE_HASH", "M49482_POOL_COUNTS_LEDGER",
               "M49482_CANDIDATE_REJUDGE", "M49482_L2A_DICT_AUTOREFRESH"):
        monkeypatch.setattr(config, _n, False)
    _gate_absent(monkeypatch)
    now = 1800000000.0
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    ret = APP.persist_pool(
        {"issues": [_issue("pkg/a.py", "m_a", 1, "dead_code", "high")]},
        root=str(root), audit_dir_path=str(audit), now=now)
    assert ret["state"] == "ok" and ret["added"] == 1
    assert "evidence_coverage" not in ret and "counts_ledger" not in ret
    payload = _read_json(APP.snapshot_path(now, root=str(root),
                                           audit_dir_path=str(audit)))
    assert "evidence_coverage" not in payload and "counts_ledger" not in payload
    assert all(not any(k.startswith("evidence_") for k in e)
               for e in payload["entries"])

    # 隔离护栏：当前测试根不得是生产仓库根；tmp_path 不在仓库根内
    prod_root = os.path.abspath(os.path.join(
        "D:" + os.sep, "xinrenlei", "tongtong-pulse-v9")).lower()
    assert os.path.abspath(ROOT).lower() != prod_root
    assert not os.path.abspath(str(tmp_path)).lower().startswith(
        os.path.abspath(ROOT).lower() + os.sep)
    _tp = os.path.abspath(str(tmp_path))
    _sys_tmp = os.path.abspath(tempfile.gettempdir())
    assert os.path.commonpath([_tp.lower(), _sys_tmp.lower()]) == _sys_tmp.lower()
