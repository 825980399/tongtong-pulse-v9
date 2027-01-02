# -*- coding: utf-8 -*-
"""★493.489 C 组 LOG-08：候选 kind 三分 + 日志对平（默认关）必测 T1–T6（全 tmp）。"""
from __future__ import annotations

import copy
import json
import logging
import os
import re

import pytest

import config
from nucleus import audit_problem_pool as AP
from nucleus import audit_problem_pool_consumer as AC
import nucleus.reasoning.PatchManager as PM_MOD


def _write_json(path, obj):
    _p = str(path)
    _d = os.path.dirname(_p)
    if _d:
        os.makedirs(_d, exist_ok=True)
    with open(_p, "w", encoding="utf-8", newline="\n") as _f:
        json.dump(obj, _f, ensure_ascii=False)


def _write_snapshot(root, audit, entries, now):
    _snap = AP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    _write_json(_snap, {"schema": AP.SCHEMA, "snapshot_day": AP.day_stamp(now),
                        "generated_at": now, "entries": entries})
    return _snap


def _entry(i, *, itype="silent_exception", severity="medium", status="open",
           first_ts=None, code=False):
    _f = f"pkg/m{i}.py"
    _m = f"fn_{i}"
    _e = {
        "id": f"id_{i}",
        "dedup_key": AP.make_dedup_key(_f, _m, itype),
        "issue_type": itype,
        "severity": severity,
        "file": _f,
        "method": _m,
        "line": 10 + i,
        "desc": f"desc-{i}",
        "status": status,
        "first_seen_ts": first_ts,
        "route": AP.classify_route(itype, False),
        "severity_invalid": False,
    }
    if code:
        _e["original_code"] = "def fn(self):\n    return 1\n"
        _e["modified_code"] = "def fn(self):\n    return 2\n"
    return _e


def _fake_gate(entry, root):
    if str(entry.get("issue_type") or "") == "dead_code":
        return False, {"action": "candidate_only", "band": "over_20",
                       "rate": 0.3158, "source": "unit"}, "candidate_only"
    return True, {}, "not_death_family"


def _cand_path(audit):
    return os.path.join(str(audit), "routes", "patch_candidates.jsonl")


def _summary_lines(caplog):
    return [r.getMessage() for r in caplog.records
            if "本拍: 认领=" in r.getMessage()]


# ============================================================ T1 默认关
def test_t1_switch_off_no_kind_and_old_log(tmp_path, monkeypatch, caplog):
    assert config.M49489_CANDIDATE_KIND_SPLIT is False
    monkeypatch.setattr(config, "M49489_CANDIDATE_KIND_SPLIT", False)
    monkeypatch.setattr(AC, "_m351_calibration_gate", _fake_gate)
    now = 1800000000.0
    root = tmp_path / "proj"
    (root / "tmp").mkdir(parents=True)
    # 三类候选路径：校准拦 / 缺码 / 有码可审批（save spy 不真实落盘）
    calls = []
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (calls.append(patch), True)[1])
    ent_cal = _entry(1, itype="dead_code", code=True)
    ent_miss = _entry(2, itype="silent_exception", code=False)
    ent_ready = _entry(3, itype="silent_exception", code=True)
    rec_cal = AC._route_patch_candidate(ent_cal, str(root), now,
                                        pending_path=str(root / "tmp" / "p.json"))
    rec_miss = AC._route_patch_candidate(ent_miss, str(root), now,
                                         pending_path=str(root / "tmp" / "p.json"))
    rec_ready = AC._route_patch_candidate(ent_ready, str(root), now,
                                          pending_path=str(root / "tmp" / "p.json"))
    for _r in (rec_cal, rec_miss, rec_ready):
        assert "kind" not in _r
        assert _r["state"] == "candidate_pending_approval"
    assert rec_cal["requires"] == ["calibration_passed"]
    assert rec_cal["approval_written"] is False and rec_cal["calibration_blocked"] is True
    assert rec_miss["requires"] == ["original_code", "modified_code"]
    assert rec_miss["approval_written"] is False and "calibration_blocked" not in rec_miss
    assert rec_ready["approval_written"] is True
    assert "rejudge_only" not in rec_ready
    assert len(calls) == 1

    # consume_pool 汇总日志无新增后缀
    audit = tmp_path / "audit"
    _write_snapshot(root, audit, [_entry(9, itype="silent_exception", code=False)],
                    now)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        r = AC.consume_pool(limit=5, root=str(root), audit_dir_path=str(audit),
                            now=now, enable=True,
                            pending_path=str(root / "tmp" / "pending.json"))
    assert r["state"] == "ok"
    lines = _summary_lines(caplog)
    assert lines
    assert "补丁候选=1" in lines[-1]
    assert "候选分类" not in lines[-1] and "写盘:" not in lines[-1]
    # 候选行无 kind
    with open(_cand_path(audit), encoding="utf-8") as _f:
        rows = [json.loads(x) for x in _f.read().splitlines() if x.strip()]
    assert rows and all("kind" not in _row for _row in rows)


# ============================================================ T2 三分互斥
def test_t2_three_kinds_mutually_exclusive(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49489_CANDIDATE_KIND_SPLIT", True)
    monkeypatch.setattr(AC, "_m351_calibration_gate", _fake_gate)
    now = 1800000000.0
    root = tmp_path / "proj"
    (root / "tmp").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (calls.append(patch), True)[1])
    rec_cal = AC._route_patch_candidate(
        _entry(1, itype="dead_code", code=True), str(root), now,
        pending_path=str(root / "tmp" / "p.json"))
    rec_miss = AC._route_patch_candidate(
        _entry(2, itype="silent_exception", code=False), str(root), now,
        pending_path=str(root / "tmp" / "p.json"))
    rec_ready = AC._route_patch_candidate(
        _entry(3, itype="silent_exception", code=True), str(root), now,
        pending_path=str(root / "tmp" / "p.json"))
    assert rec_cal["kind"] == "calibration_blocked"
    assert rec_miss["kind"] == "missing_code"
    assert rec_ready["kind"] == "candidate_ready"
    assert {rec_cal["kind"], rec_miss["kind"], rec_ready["kind"]} == {
        "calibration_blocked", "missing_code", "candidate_ready"}
    for _r in (rec_cal, rec_miss, rec_ready):
        assert _r["state"] == "candidate_pending_approval"
    assert rec_cal["requires"] == ["calibration_passed"]
    assert rec_cal["approval_written"] is False
    assert rec_cal["calibration_blocked"] is True
    assert rec_miss["requires"] == ["original_code", "modified_code"]
    assert rec_miss["approval_written"] is False
    assert rec_ready["approval_written"] is True
    assert rec_ready["approval_patch_id"] == "pool_" + rec_ready["id"]
    assert len(calls) == 1
    # kind 是新增字段，不替代 state
    assert all(_r["state"] != _r["kind"] for _r in (rec_cal, rec_miss, rec_ready))


# ============================================================ T3 不伪造成功
def test_t3_no_fake_approval_written(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49489_CANDIDATE_KIND_SPLIT", True)
    monkeypatch.setattr(AC, "_m351_calibration_gate", _fake_gate)
    now = 1800000000.0
    root = tmp_path / "proj"
    (root / "tmp").mkdir(parents=True)
    prod_pending = root / "data" / "patches" / "pending_patches.json"
    calls = []
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (calls.append(patch), True)[1])

    # rejudge-only
    rec_rj = AC._route_patch_candidate(
        _entry(1, code=True), str(root), now,
        pending_path=str(root / "tmp" / "p.json"), rejudge=True)
    assert rec_rj["kind"] == "candidate_ready"
    assert rec_rj["approval_written"] is False
    assert rec_rj["rejudge_only"] is True
    assert rec_rj["requires"] == []
    assert not calls

    # 注入路径越界被拒（落在 root 外，结构守卫拒绝）
    bad_path = str(tmp_path / "outside" / "pending.json")
    rec_bad = AC._route_patch_candidate(
        _entry(2, code=True), str(root), now, pending_path=bad_path)
    assert rec_bad["kind"] == "candidate_ready"
    assert rec_bad["approval_written"] is False
    assert rec_bad["pending_path_rejected"] == "outside_isolation_root"
    assert rec_bad["requires"] == ["valid_pending_path"]
    assert not calls

    # save 返回 False
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: (calls.append(patch), False)[1])
    rec_false = AC._route_patch_candidate(
        _entry(3, code=True), str(root), now,
        pending_path=str(root / "tmp" / "p.json"))
    assert rec_false["kind"] == "candidate_ready"
    assert rec_false["approval_written"] is False
    assert len(calls) == 1

    # save 抛异常
    def _boom(self, patch):
        calls.append(patch)
        raise RuntimeError("save boom")

    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch", _boom)
    rec_err = AC._route_patch_candidate(
        _entry(4, code=True), str(root), now,
        pending_path=str(root / "tmp" / "p.json"))
    assert rec_err["kind"] == "candidate_ready"
    assert rec_err["approval_written"] is False
    assert "RuntimeError" in rec_err["approval_error"]
    assert len(calls) == 2
    assert not prod_pending.exists()


# ============================================================ T4 candidate_kind_of 兼容反推
def test_t4_candidate_kind_of_old_rows_readonly(tmp_path):
    p = tmp_path / "candidates.jsonl"
    old_rows = [
        {"id": "a", "state": "candidate_pending_approval",
         "calibration_blocked": True, "requires": ["calibration_passed"],
         "approval_written": False},
        {"id": "b", "state": "candidate_pending_approval",
         "requires": ["original_code", "modified_code"],
         "approval_written": False},
        {"id": "c", "state": "candidate_pending_approval",
         "requires": ["calibration_passed"], "approval_written": True},
        {"id": "d", "kind": "missing_code", "calibration_blocked": True,
         "requires": ["original_code"]},
        {"id": "e", "kind": "candidate_ready", "calibration_blocked": True},
        {"id": "f", "kind": "calibration_blocked"},
        {"id": "g", "requires": []},
        {"id": "h", "calibration_blocked": False, "requires": "original_code"},
    ]
    with open(p, "w", encoding="utf-8", newline="\n") as _f:
        for _r in old_rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    before = p.read_bytes()
    mt = os.stat(str(p)).st_mtime_ns
    assert AC.candidate_kind_of(old_rows[0]) == "calibration_blocked"
    assert AC.candidate_kind_of(old_rows[1]) == "missing_code"
    assert AC.candidate_kind_of(old_rows[2]) == "candidate_ready"
    assert AC.candidate_kind_of(old_rows[3]) == "missing_code"
    assert AC.candidate_kind_of(old_rows[4]) == "candidate_ready"
    assert AC.candidate_kind_of(old_rows[5]) == "calibration_blocked"
    assert AC.candidate_kind_of(old_rows[6]) == "candidate_ready"
    assert AC.candidate_kind_of(old_rows[7]) == "candidate_ready"
    assert AC.candidate_kind_of(None) == "unknown"
    assert AC.candidate_kind_of([1, 2]) == "unknown"
    assert AC.candidate_kind_of("x") == "unknown"
    assert p.read_bytes() == before
    assert os.stat(str(p)).st_mtime_ns == mt


# ============================================================ T5 日志对平 + 重复 id
def test_t5_summary_log_parity_and_duplicate(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "M49489_CANDIDATE_KIND_SPLIT", True)
    monkeypatch.setattr(config, "M49488_CLAIM_LEDGER", False)
    monkeypatch.setattr(config, "M49482_CANDIDATE_REJUDGE", False)
    monkeypatch.setattr(AC, "_m351_calibration_gate", _fake_gate)
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: True)
    now = 1800000000.0
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    (root / "tmp").mkdir(parents=True)
    # 三类候选：校准拦(dead_code+code) / 缺码 / 有码可审批
    entries = [
        _entry(1, itype="dead_code", code=True, first_ts=now - 10),
        _entry(2, itype="silent_exception", code=False, first_ts=now - 20),
        _entry(3, itype="silent_exception", code=True, first_ts=now - 30),
    ]
    # 预置 1 条重复 id（与候选 3 同 id）旧行，须计入已有、旧行不改
    dup_id = AC._dedup_key_of(entries[2])
    _cp = _cand_path(audit)
    os.makedirs(os.path.dirname(_cp), exist_ok=True)
    old_line = json.dumps({"id": dup_id, "state": "candidate_pending_approval",
                           "desc": "OLD_ROW_SENTINEL"}, ensure_ascii=False)
    old_bytes = (old_line + "\n").encode("utf-8")
    with open(_cp, "wb") as _f:
        _f.write(old_bytes)
    _write_snapshot(root, audit, copy.deepcopy(entries), now)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        r = AC.consume_pool(limit=10, root=str(root), audit_dir_path=str(audit),
                            now=now, enable=True,
                            pending_path=str(root / "tmp" / "pending.json"))
    assert r["state"] == "ok"
    lines = _summary_lines(caplog)
    assert len(lines) == 1
    line = lines[0]
    assert "补丁候选=3" in line
    m = re.search(r"｜候选分类: 可审批=(\d+) 缺码=(\d+) 校准拦=(\d+)"
                  r"｜写盘: 新增=(\d+) 已有=(\d+) 更新=(\d+)", line)
    assert m, line
    _ok, _miss, _cal, _app, _skip, _upd = [int(x) for x in m.groups()]
    assert (_ok, _miss, _cal) == (1, 1, 1)
    assert _ok + _miss + _cal == 3
    assert _app + _skip + _upd == 3
    assert _upd == 0 and _skip == 1 and _app == 2
    # grep 补丁候选= 仍命中
    assert "补丁候选=" in line
    # 台账文件仅追加、旧行字节不变、新增行数=appended
    new_bytes = open(_cp, "rb").read()
    assert new_bytes.startswith(old_bytes)
    new_lines = new_bytes.decode("utf-8").splitlines()
    assert len(new_lines) - 1 == _app
    new_rows = [json.loads(x) for x in new_lines[1:]]
    assert len(new_rows) == 2
    for _row in new_rows:
        assert _row.get("kind") in AC.CANDIDATE_KIND_VALUES
        assert _row["state"] == "candidate_pending_approval"
    assert json.loads(new_lines[0]) == json.loads(old_line)
    assert "OLD_ROW_SENTINEL" in new_lines[0]

    # 无候选分支：等式仍为 0/0（enable=True 无可消费条目时日志不打印；应用 pool 空场景
    # 走 _write_snapshot 空 entries 得 noop 无汇总行；此处覆盖有候选但只有非 patch 路由）
    root2 = tmp_path / "proj2"
    audit2 = tmp_path / "audit2"
    (root2 / "tmp").mkdir(parents=True)
    _write_snapshot(root2, audit2, [_entry(9, itype="reflection", severity="low",
                                           first_ts=now - 5)], now)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        r2 = AC.consume_pool(limit=5, root=str(root2), audit_dir_path=str(audit2),
                             now=now, enable=True,
                             pending_path=str(root2 / "tmp" / "pending.json"))
    assert r2["state"] == "ok"
    line2 = _summary_lines(caplog)[-1]
    assert "补丁候选=0" in line2
    m2 = re.search(r"｜候选分类: 可审批=(\d+) 缺码=(\d+) 校准拦=(\d+)"
                   r"｜写盘: 新增=(\d+) 已有=(\d+) 更新=(\d+)", line2)
    assert m2 and [int(x) for x in m2.groups()] == [0, 0, 0, 0, 0, 0]


# ============================================================ T6 边界/回滚/历史行
def test_t6_boundaries_and_history_preserved(tmp_path, monkeypatch, caplog):
    assert config.M49489_CANDIDATE_KIND_SPLIT is False
    assert config.ENABLE_PATCH_GENERATOR is False
    assert config.M49488_CLAIM_LEDGER is False
    assert config.M49488_LOW_CAP_EXEMPT_CLAIMED is False
    assert AP.STATUS_OPEN not in AP._LEGAL_TRANSITIONS[AP.STATUS_FIXED]
    assert AP._LEGAL_TRANSITIONS[AP.STATUS_FIXED] == (
        AP.STATUS_VERIFIED, AP.STATUS_CLAIMED, AP.STATUS_WONTFIX,
        AP.STATUS_TARGET_DRIFTED)
    monkeypatch.setattr(AC, "_m351_calibration_gate", _fake_gate)
    monkeypatch.setattr(PM_MOD.PatchManager, "save_pending_patch",
                        lambda self, patch: True)
    now = 1800000000.0

    # 历史旧行（无 kind）不被重写/删除；新行在开关开/关时形态正确
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    (root / "tmp").mkdir(parents=True)
    _cp = _cand_path(audit)
    os.makedirs(os.path.dirname(_cp), exist_ok=True)
    hist = [{"id": f"hist_{i}", "state": "candidate_pending_approval",
             "desc": f"history-{i}"} for i in range(5)]
    hist_bytes = "".join(json.dumps(x, ensure_ascii=False) + "\n"
                        for x in hist).encode("utf-8")
    with open(_cp, "wb") as _f:
        _f.write(hist_bytes)
    _write_snapshot(root, audit, [_entry(1, itype="silent_exception", code=False)],
                    now)
    monkeypatch.setattr(config, "M49489_CANDIDATE_KIND_SPLIT", True)
    r_on = AC.consume_pool(limit=5, root=str(root), audit_dir_path=str(audit),
                           now=now, enable=True,
                           pending_path=str(root / "tmp" / "pending.json"))
    assert r_on["state"] == "ok" and r_on["claimed"] == 1
    b_on = open(_cp, "rb").read()
    assert b_on.startswith(hist_bytes)
    lines_on = b_on.decode("utf-8").splitlines()
    assert len(lines_on) == 6
    assert [json.loads(x) for x in lines_on[:5]] == hist
    assert json.loads(lines_on[5])["kind"] == "missing_code"
    # 返回 dict 既有键值保持（不含 493.489 新增键）
    for _k in ("state", "consumed", "claimed", "pool_total", "open_before",
               "routes", "appended", "skipped", "traces"):
        assert _k in r_on

    # 同批开关关（新根）→ 无 kind，日志无追加段，返回旧键集合一致
    root2 = tmp_path / "proj2"
    audit2 = tmp_path / "audit2"
    (root2 / "tmp").mkdir(parents=True)
    _write_snapshot(root2, audit2,
                    [_entry(1, itype="silent_exception", code=False)], now)
    monkeypatch.setattr(config, "M49489_CANDIDATE_KIND_SPLIT", False)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        r_off = AC.consume_pool(limit=5, root=str(root2),
                                audit_dir_path=str(audit2), now=now,
                                enable=True,
                                pending_path=str(root2 / "tmp" / "pending.json"))
    assert r_off["state"] == "ok" and r_off["claimed"] == 1
    rows2 = [json.loads(x) for x in
             open(_cand_path(audit2), encoding="utf-8").read().splitlines()
             if x.strip()]
    assert rows2 and all("kind" not in _r for _r in rows2)
    line_off = _summary_lines(caplog)[-1]
    assert "候选分类" not in line_off and "写盘:" not in line_off
    for _k in ("state", "consumed", "claimed", "pool_total", "open_before",
               "routes", "appended", "skipped", "traces"):
        assert r_on[_k] == r_off[_k]
