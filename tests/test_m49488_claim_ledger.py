# -*- coding: utf-8 -*-
"""★493.488 C 组 LOG-07：认领台账 + 低危限额认领豁免影子（默认关）必测 T1–T7（全 tmp）。"""
from __future__ import annotations

import builtins
import copy
import json
import logging
import os

import pytest

import config
from nucleus import audit_problem_pool as AP
from nucleus import audit_problem_pool_consumer as AC


def _write_json(path, obj) -> None:
    _p = str(path)
    _d = os.path.dirname(_p)
    if _d:
        os.makedirs(_d, exist_ok=True)
    with open(_p, "w", encoding="utf-8", newline="\n") as _f:
        json.dump(obj, _f, ensure_ascii=False)


def _entry(i, *, status="open", severity="low", itype="print_debug",
           first_ts=None, desc=None):
    _f = f"pkg/m{i}.py"
    _m = f"fn_{i}"
    return {
        "id": f"id_{i}",
        "dedup_key": AP.make_dedup_key(_f, _m, itype),
        "issue_type": itype,
        "severity": severity,
        "file": _f,
        "method": _m,
        "line": 10 + i,
        "desc": desc or f"desc-{i}",
        "status": status,
        "first_seen_ts": first_ts,
        "route": AP.classify_route(itype, False),
        "severity_invalid": False,
    }


def _write_snapshot(root, audit, entries, now):
    _snap = AP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    _write_json(_snap, {"schema": AP.SCHEMA, "snapshot_day": AP.day_stamp(now),
                        "generated_at": now, "entries": entries})
    return _snap


def _gate_off(monkeypatch):
    monkeypatch.setattr(AP, "_m349_gate_field", lambda: "ABSENT")


def _read_ledger(audit, now):
    _p = os.path.join(str(audit), "claim_ledger_%s.jsonl" % AP.day_stamp(now))
    if not os.path.isfile(_p):
        return _p, []
    with open(_p, encoding="utf-8") as _f:
        _lines = [x for x in _f.read().splitlines() if x.strip()]
    return _p, [json.loads(x) for x in _lines]


# ============================================================ T1 默认开关 + 旧算法一致
def test_t1_default_switches_and_old_cap_identical(tmp_path, monkeypatch):
    assert config.M49488_CLAIM_LEDGER is False
    assert config.M49488_LOW_CAP_EXEMPT_CLAIMED is False
    now = 1800000000.0
    rows = [
        _entry(1, status="claimed", first_ts=now - 10),
        _entry(2, status="open", first_ts=now - 20),
        _entry(3, status="claimed", first_ts=now - 30),
        _entry(4, status="open", first_ts=now - 40),
    ]
    monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", False)
    kept, dropped = AP.cap_low_severity(rows, cap=2)
    # 旧算法：可推进优先 → first_seen 新优先 → 保留 id 1,2；保序重建；dropped 为其余
    assert [e["id"] for e in kept] == ["id_1", "id_2"]
    assert [e["id"] for e in dropped] == ["id_3", "id_4"]
    # 显式传参关闭也一致
    kept2, dropped2 = AP.cap_low_severity(rows, cap=2, exempt_claimed=False)
    assert [e["id"] for e in kept2] == [e["id"] for e in kept]
    assert [e["id"] for e in dropped2] == [e["id"] for e in dropped]
    # 原 entries 未被改写/重排
    assert [e["id"] for e in rows] == ["id_1", "id_2", "id_3", "id_4"]
    assert rows[0]["status"] == "claimed" and rows[0]["first_seen_ts"] == now - 10

    # persist_pool：默认关只多两个影子计数键（payload + 返回），业务字段不变
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    seed = [
        _entry(1, status="claimed", first_ts=now - 10),
        _entry(2, status="open", first_ts=now - 20),
        _entry(3, status="claimed", first_ts=now - 30),
        _entry(4, status="open", first_ts=now - 40),
    ]
    _gate_off(monkeypatch)
    monkeypatch.setattr(AP, "MAX_LOW_ENTRIES", 2)
    _write_snapshot(root, audit, copy.deepcopy(seed), now)
    ret = AP.persist_pool({"issues": []}, root=str(root),
                          audit_dir_path=str(audit), now=now)
    assert ret["state"] == "ok" and ret["total"] == 2
    assert "would_drop_claimed" in ret and "would_drop_open" in ret
    snap_path = AP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    with open(snap_path, encoding="utf-8") as _f:
        payload = json.load(_f)
    assert payload["total_entries"] == 2
    assert payload["low_severity_capped"] == 2
    assert payload["would_drop_claimed"] == 1
    assert payload["would_drop_open"] == 2
    assert [e["id"] for e in payload["entries"]] == ["id_1", "id_2"]
    assert payload["status_counts"]["claimed"] == 1
    assert payload["status_counts"]["open"] == 1
    for _e in payload["entries"]:
        assert "_m49488" not in json.dumps(_e)
    # 未创建认领台账文件
    assert not os.path.exists(os.path.join(str(audit), "claim_ledger_%s.jsonl"
                                           % AP.day_stamp(now)))


# ============================================================ T2 台账开关开：多路由认领追加
def test_t2_claim_ledger_multiroute(tmp_path, monkeypatch):
    now = 1800000000.0
    entries = [
        _entry(1, status="open", severity="medium",
               itype="silent_exception", first_ts=now - 10,
               desc="SECRET_DESC_MARKER_PATCH"),
        _entry(2, status="open", severity="low", itype="reflection",
               first_ts=now - 20, desc="SECRET_DESC_MARKER_OPT"),
        _entry(3, status="open", severity="medium", itype="pollution",
               first_ts=now - 30, desc="SECRET_DESC_MARKER_CLN"),
    ]

    def _run(root, audit, ledger_on):
        _write_snapshot(root, audit, copy.deepcopy(entries), now)
        monkeypatch.setattr(config, "M49488_CLAIM_LEDGER", ledger_on)
        monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", False)
        r = AC.consume_pool(limit=10, root=str(root),
                            audit_dir_path=str(audit), now=now,
                            enable=True)
        return r

    r_off = _run(tmp_path / "p_off", tmp_path / "a_off", False)
    assert "claim_ledger_appended" not in r_off
    assert not os.path.exists(os.path.join(str(tmp_path / "a_off"),
                                           "claim_ledger_%s.jsonl" % AP.day_stamp(now)))

    r_on = _run(tmp_path / "p_on", tmp_path / "a_on", True)
    assert r_on["state"] == "ok"
    assert r_on["consumed"] == 3 and r_on["claimed"] == 3
    assert r_on["claim_ledger_appended"] == 3
    assert r_on["claim_ledger_duplicate"] == 0
    assert r_on["claim_ledger_failed"] == 0
    # 原有键/值语义与关时一致
    for _k in ("state", "consumed", "claimed", "pool_total", "open_before",
               "routes", "appended", "skipped"):
        assert r_on[_k] == r_off[_k]
    _p, rows = _read_ledger(tmp_path / "a_on", now)
    assert _p.endswith("claim_ledger_%s.jsonl" % AP.day_stamp(now))
    assert len(rows) == 3
    expect_keys = {"dedup_key", "round_id", "route", "severity", "pool_total",
                   "open_before", "ts", "first_seen_ts", "source"}
    for _r in rows:
        assert set(_r.keys()) == expect_keys
        assert _r["source"] == "consume_pool"
        assert _r["pool_total"] == 3 and _r["open_before"] == 3
        assert _r["ts"] == now
        assert _r["severity"] in ("low", "medium")
        assert _r["first_seen_ts"] is not None
    assert len({_r["round_id"] for _r in rows}) == 1
    assert {_r["route"] for _r in rows} == {
        AP.ROUTE_PATCH_POOL, AP.ROUTE_OPTIMIZE_LIST, AP.ROUTE_CLEANUP_QUEUE}
    assert {_r["dedup_key"] for _r in rows} == {e["dedup_key"] for e in entries}
    with open(_p, encoding="utf-8") as _f:
        _raw = _f.read()
    for _bad in ("SECRET_DESC_MARKER", "desc-", "original_code", "modified_code",
                 "\ufeff"):
        assert _bad not in _raw
    # 两路池快照均认领 3 条
    lp_on = AP.load_pool(str(tmp_path / "p_on"), str(tmp_path / "a_on"), now)
    lp_off = AP.load_pool(str(tmp_path / "p_off"), str(tmp_path / "a_off"), now)
    assert lp_on["state"] == "ok" and lp_off["state"] == "ok"
    assert sorted(e["status"] for e in lp_on["entries"]) == ["claimed"] * 3
    assert sorted(e["status"] for e in lp_off["entries"]) == ["claimed"] * 3


# ============================================================ T3 幂等 + 只追加
def test_t3_idempotent_and_append_only(tmp_path, monkeypatch):
    now = 1800000000.0
    d = tmp_path / "audit"
    path = str(d / "claim_ledger_20270115.jsonl")
    row = {"dedup_key": "k1", "round_id": "r1", "route": "patch_pool",
           "severity": "low", "pool_total": 1, "open_before": 1,
           "ts": now, "first_seen_ts": now - 1, "source": "consume_pool"}
    r1 = AC._m49488_append_claim_ledger(path, [row])
    assert r1 == {"appended": 1, "duplicate": 0, "failed": 0}
    b1 = open(path, "rb").read()
    r2 = AC._m49488_append_claim_ledger(path, [dict(row)])
    assert r2["appended"] == 0 and r2["duplicate"] == 1 and r2["failed"] == 0
    assert open(path, "rb").read() == b1
    # 不同 round 同 key 可追加；同批重复也拒
    row_other = dict(row, round_id="r2")
    r3 = AC._m49488_append_claim_ledger(path, [dict(row), row_other, dict(row_other)])
    assert r3["appended"] == 1 and r3["duplicate"] == 2 and r3["failed"] == 0
    b3 = open(path, "rb").read()
    assert b3.startswith(b1)
    lines = [json.loads(x) for x in b3.decode("utf-8").splitlines() if x.strip()]
    assert len(lines) == 2
    assert lines[0] == row and lines[1]["round_id"] == "r2"

    # consume_pool 多次同 round 重复认领（set_status spy 保持 open）→ duplicate 计数
    root = tmp_path / "proj"
    audit = tmp_path / "audit2"
    _write_snapshot(root, audit, [_entry(1, status="open", severity="low",
                                         first_ts=now - 10)], now)
    monkeypatch.setattr(config, "M49488_CLAIM_LEDGER", True)
    calls = []

    def _spy_set_status(*a, **k):
        calls.append((a, k))
        return {"changed": True}

    monkeypatch.setattr(AP, "set_status", _spy_set_status)
    # 让 action 队列写成功且路径在 tmp
    r_first = AC.consume_pool(limit=5, root=str(root),
                              audit_dir_path=str(audit), now=now, enable=True)
    r_second = AC.consume_pool(limit=5, root=str(root),
                               audit_dir_path=str(audit), now=now, enable=True)
    assert r_first["state"] == "ok" and r_first["claim_ledger_appended"] == 1
    assert r_second["state"] == "ok"
    assert r_second["claim_ledger_appended"] == 0
    assert r_second["claim_ledger_duplicate"] == 1
    assert r_second["claim_ledger_failed"] == 0
    _p, lrows = _read_ledger(audit, now)
    assert len(lrows) == 1
    assert len(calls) == 2


# ============================================================ T4 故障隔离 + dry_run
def test_t4_failure_isolation_and_dry_run(tmp_path, monkeypatch):
    now = 1800000000.0
    entries = [
        _entry(1, status="open", severity="low", itype="reflection",
               first_ts=now - 10),
        _entry(2, status="open", severity="medium", itype="pollution",
               first_ts=now - 20),
    ]
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    _write_snapshot(root, audit, copy.deepcopy(entries), now)
    monkeypatch.setattr(config, "M49488_CLAIM_LEDGER", True)
    real_open = builtins.open

    def _fail_ledger_open(file, mode="r", *a, **k):
        if "claim_ledger_" in str(file) and any(_c in str(mode) for _c in "aw+"):
            raise OSError("simulated permission denied")
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", _fail_ledger_open)
    r = AC.consume_pool(limit=5, root=str(root),
                        audit_dir_path=str(audit), now=now, enable=True)
    assert r["state"] == "ok"
    assert r["consumed"] == 2 and r["claimed"] == 2
    assert r["claim_ledger_appended"] == 0
    assert r["claim_ledger_failed"] >= 1
    lp = AP.load_pool(str(root), str(audit), now)
    assert sorted(e["status"] for e in lp["entries"]) == ["claimed", "claimed"]
    assert os.path.isfile(os.path.join(str(audit), "routes",
                                       "patch_candidates.jsonl")) is False
    # optimize 行动队列已写（认领未回滚）
    assert os.path.isdir(os.path.join(str(root), "data", "reports", "optimize"))
    assert not os.path.exists(os.path.join(str(audit), "claim_ledger_%s.jsonl"
                                           % AP.day_stamp(now)))

    # dry_run=True：零台账写、不改状态
    root2 = tmp_path / "proj_dry"
    audit2 = tmp_path / "audit_dry"
    _write_snapshot(root2, audit2, copy.deepcopy(entries), now)
    monkeypatch.setattr(builtins, "open", real_open)
    r_dry = AC.consume_pool(limit=5, root=str(root2),
                            audit_dir_path=str(audit2), now=now,
                            enable=True, dry_run=True)
    assert r_dry["state"] == "ok" and r_dry["dry_run"] is True
    assert r_dry.get("claim_ledger_appended", 0) == 0
    assert not os.path.exists(os.path.join(str(audit2),
                                           "claim_ledger_%s.jsonl" % AP.day_stamp(now)))
    lp2 = AP.load_pool(str(root2), str(audit2), now)
    assert sorted(e["status"] for e in lp2["entries"]) == ["open", "open"]


# ============================================================ T5 影子计数与 INFO（默认关）
def test_t5_shadow_counts_default_off(tmp_path, monkeypatch, caplog):
    now = 1800000000.0
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    seed = [
        _entry(1, status="claimed", first_ts=now - 10),   # 新
        _entry(2, status="open", first_ts=now - 20),
        _entry(3, status="claimed", first_ts=now - 30),   # 旧
        _entry(4, status="open", first_ts=now - 40),
    ]
    _gate_off(monkeypatch)
    monkeypatch.setattr(AP, "MAX_LOW_ENTRIES", 2)
    monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", False)
    _write_snapshot(root, audit, copy.deepcopy(seed), now)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        ret = AP.persist_pool({"issues": []}, root=str(root),
                              audit_dir_path=str(audit), now=now)
    # 实际（旧）算法：保留 first_seen 最新 id1,id2；丢 id3(id? old排序) 与 id4
    assert ret["total"] == 2
    snap_path = AP.snapshot_path(now, root=str(root), audit_dir_path=str(audit))
    payload = json.load(open(snap_path, encoding="utf-8"))
    # 旧算法排序：actionable 同级按 -first_ts：id1(-10),id2(-20),id3(-30),id4(-40)
    assert [e["id"] for e in payload["entries"]] == ["id_1", "id_2"]
    assert payload["low_severity_capped"] == 2
    # 实际丢弃 [id3 claimed, id4 open] ⇒ 现状丢 claimed=1
    # 假想豁免 claimed：保留 claimed id1,id3（2条=cap），丢弃全部未认领 open id2,id4 ⇒ would_drop_open=2
    assert payload["would_drop_claimed"] == 1
    assert payload["would_drop_open"] == 2
    assert ret["would_drop_claimed"] == 1 and ret["would_drop_open"] == 2
    # 业务状态/时间/顺序不变
    assert payload["entries"][0]["status"] == "claimed"
    assert payload["entries"][1]["status"] == "open"
    assert payload["status_counts"]["claimed"] == 1
    assert payload["status_counts"]["open"] == 1
    assert payload["entries"][0]["first_seen_ts"] == now - 10
    assert payload["entries"][1]["first_seen_ts"] == now - 20
    lines = [r.getMessage() for r in caplog.records]
    info = [m for m in lines if "[367低危限额][影子]" in m]
    assert info
    assert "would_drop_claimed=1 would_drop_open=2" in info[-1]


# ============================================================ T6 豁免 ENFORCE 路径
def test_t6_exempt_enforce_paths(tmp_path, monkeypatch, caplog):
    now = 1800000000.0
    rows = [
        _entry(1, status="open", severity="low", first_ts=now - 10),
        _entry(2, status="claimed", severity="low", first_ts=now - 50),
        _entry(3, status="open", severity="low", first_ts=now - 20),
        _entry(4, status="claimed", severity="low", first_ts=now - 60),
        _entry(5, status="open", severity="high", first_ts=now - 70),
    ]
    monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", True)
    # claimed 2 <= cap 3 ⇒ 两个 claimed 全留，未认领 low 只占剩余 1（最新 id1）
    kept, dropped = AP.cap_low_severity(rows, cap=3)
    assert [e["id"] for e in kept] == ["id_1", "id_2", "id_4", "id_5"]
    assert [e["id"] for e in dropped] == ["id_3"]
    assert len([e for e in kept if e["severity"] == "low"]) == 3
    # 显式传参同样生效（不依赖 config）
    monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", False)
    kept_p, dropped_p = AP.cap_low_severity(rows, cap=3, exempt_claimed=True)
    assert [e["id"] for e in kept_p] == ["id_1", "id_2", "id_4", "id_5"]
    assert [e["id"] for e in dropped_p] == ["id_3"]

    # claimed 自身超 cap：WARNING + 按最老 first_seen_ts 先裁至 cap；open 全丢
    rows_over = [
        _entry(1, status="claimed", first_ts=now - 30),  # mid
        _entry(2, status="open", first_ts=now - 10),
        _entry(3, status="claimed", first_ts=now - 50),  # oldest -> 裁
        _entry(4, status="claimed", first_ts=now - 20),  # newest
        _entry(5, severity="medium", status="open", first_ts=now - 40),
    ]
    monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", True)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        kept_o, dropped_o = AP.cap_low_severity(rows_over, cap=2)
    assert [e["id"] for e in kept_o] == ["id_1", "id_4", "id_5"]
    assert {e["id"] for e in dropped_o} == {"id_2", "id_3"}
    assert len([e for e in kept_o if e["severity"] == "low"]) == 2
    warn_lines = [r.getMessage() for r in caplog.records
                  if "claimed超限" in r.getMessage()]
    assert warn_lines and "最老" in warn_lines[0] and "cap=2" in warn_lines[0]
    # 原始条目未被改写/重排
    assert [e["id"] for e in rows_over] == ["id_1", "id_2", "id_3", "id_4", "id_5"]
    assert rows_over[2]["first_seen_ts"] == now - 50

    # 未超限：原样返回全部、无丢弃、无警告
    small = [rows[0], rows[1], rows[4]]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        kept_s, dropped_s = AP.cap_low_severity(small, cap=10)
    assert kept_s == small and dropped_s == []
    assert not [r for r in caplog.records if "claimed超限" in r.getMessage()]


# ============================================================ T7 状态机/边界
def test_t7_state_machine_and_boundaries(tmp_path, monkeypatch):
    assert AP.STATUS_OPEN not in AP._LEGAL_TRANSITIONS[AP.STATUS_FIXED]
    assert AP.MAX_LOW_ENTRIES == 2000
    assert AP.MAX_POOL_ENTRIES == 5000
    now = 1800000000.0
    old = _entry(1, status="open", first_ts=now - 100)
    old["first_seen_ts"] = now - 100
    new = _entry(1, status="open", first_ts=now - 1)
    merged, _added, _updated = AP._merge([old], [new], now)
    assert merged[0]["first_seen_ts"] == now - 100
    # cap 逻辑不重置 first_seen_ts / 不改 status
    rows = [
        _entry(1, status="claimed", first_ts=now - 10),
        _entry(2, status="open", first_ts=now - 20),
        _entry(3, status="claimed", first_ts=now - 30),
    ]
    before = copy.deepcopy(rows)
    monkeypatch.setattr(config, "M49488_LOW_CAP_EXEMPT_CLAIMED", True)
    AP.cap_low_severity(rows, cap=1)
    assert rows == before
    assert [e["first_seen_ts"] for e in rows] == [now - 10, now - 20, now - 30]

    # consume_pool 认领循环只发 STATUS_CLAIMED，无 claimed->open 自动调用
    root = tmp_path / "proj"
    audit = tmp_path / "audit"
    _write_snapshot(root, audit, [_entry(1, status="open", severity="low",
                                         first_ts=now - 10)], now)
    monkeypatch.setattr(config, "M49488_CLAIM_LEDGER", True)
    seen_status = []

    def _spy(*a, **k):
        seen_status.append(a[1] if len(a) > 1 else k.get("new_status"))
        return {"changed": True}

    monkeypatch.setattr(AP, "set_status", _spy)
    r = AC.consume_pool(limit=5, root=str(root),
                        audit_dir_path=str(audit), now=now, enable=True)
    assert r["state"] == "ok"
    assert seen_status and all(s == AP.STATUS_CLAIMED for s in seen_status)
    assert AP.STATUS_OPEN not in seen_status
    # 台账只新增字段不污染旧键
    for _k in ("state", "consumed", "claimed", "pool_total", "open_before",
               "routes", "appended", "skipped", "traces"):
        assert _k in r
