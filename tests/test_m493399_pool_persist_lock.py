# -*- coding: utf-8 -*-
import json
import threading
import time
from pathlib import Path

import pytest

import nucleus.audit_problem_pool as APP


def _issue(i: int, *, file: str = "organs/body/PulseLung.py", severity: str = "low",
           itype: str = "silent_exception", method: str | None = None):
    return {
        "file": file,
        "method": method if method is not None else f"m493399_{i}",
        "line": 10 + i,
        "type": itype,
        "severity": severity,
        "description": f"夹具问题 {i}",
        "suggestion": "修复建议",
        "desc": f"夹具问题 {i}",
    }


def _paths(tmp_path):
    _audit = tmp_path / "audit"
    return str(tmp_path), str(_audit)


def _gate_stub(monkeypatch, value="ABSENT"):
    calls = []
    monkeypatch.setattr(APP, "_m349_gate_field", lambda: (calls.append(1) or value))
    return calls


def test_t1_batch_gate_read_once_for_300_issues_and_default_old_path(tmp_path, monkeypatch):
    root, audit = _paths(tmp_path)
    calls = _gate_stub(monkeypatch, "ABSENT")
    import nucleus.evolution.official_verdict_read as OVR
    rd_calls = []
    monkeypatch.setattr(OVR, "read_verdict",
                        lambda *a, **k: (rd_calls.append(1) or {"verdict": "ABSENT"}))
    # 直接走真实 _m349_gate_field -> gate_field -> (monkeypatched) read_verdict
    def real_gate():
        calls.append(1)
        from nucleus.evolution.official_verdict_read import gate_field
        return str(gate_field())
    monkeypatch.setattr(APP, "_m349_gate_field", real_gate)
    calls.clear()
    issues = [_issue(i, file=f"organs/body/PulseOrgan{i % 5}.py") for i in range(300)]
    r = APP.persist_pool({"issues": issues}, root=root, audit_dir_path=audit, now=1797744000.0)
    assert r["state"] == "ok" and r["total"] == 300 and r["added"] == 300
    assert len(calls) == 1, f"_m349_gate_field 应只读 1 次，实际 {len(calls)}"
    assert len(rd_calls) == 1, f"read_verdict 应只读 1 次，实际 {len(rd_calls)}"
    lp = APP.load_pool(root, audit, 1797744000.0)
    assert lp["state"] == "ok" and len(lp["entries"]) == 300
    assert {e["gate"] for e in lp["entries"]} == {"ABSENT"}
    # entry_from_issue 单独调用不传 gate 时仍走旧路径（每次读一次）
    before = len(calls)
    e = APP.entry_from_issue(_issue(999), now=1797744000.0)
    assert e and e["gate"] == "ABSENT" and len(calls) == before + 1
    # 传入 gate 时不重复读
    e2 = APP.entry_from_issue(_issue(999), now=1797744000.0, gate="CLOSED")
    assert e2 and e2["gate"] == "CLOSED" and len(calls) == before + 1


def test_t2_missing_or_unreadable_verdict_stays_absent_not_open(tmp_path, monkeypatch):
    root, audit = _paths(tmp_path)
    import nucleus.evolution.official_verdict_read as OVR
    missing = tmp_path / "nope_verdict.json"
    monkeypatch.setattr(OVR, "verdict_path", lambda project_root=None: str(missing))
    r = APP.persist_pool({"issues": [_issue(1)]}, root=root, audit_dir_path=audit, now=1797744000.0)
    assert r["state"] == "ok"
    lp = APP.load_pool(root, audit, 1797744000.0)
    assert lp["entries"][0]["gate"] == "ABSENT" and lp["entries"][0]["gate"] != "OPEN"
    bad = tmp_path / "bad_verdict.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(OVR, "verdict_path", lambda project_root=None: str(bad))
    r2 = APP.persist_pool({"issues": [_issue(2)]}, root=root, audit_dir_path=audit, now=1797744001.0)
    assert r2["state"] == "ok"
    lp2 = APP.load_pool(root, audit, 1797744001.0)
    gates = {e["gate"] for e in lp2["entries"]}
    assert "OPEN" not in gates and gates <= {"ABSENT", "UNAVAILABLE"}


def test_t3_serialized_persist_reloads_merges_no_lost_update(tmp_path, monkeypatch):
    root, audit = _paths(tmp_path)
    _gate_stub(monkeypatch, "ABSENT")
    now = 1797744000.0
    i_old = _issue(1, method="old_method")
    r0 = APP.persist_pool({"issues": [i_old]}, root=root, audit_dir_path=audit, now=now)
    assert r0["state"] == "ok" and r0["added"] == 1
    old_key = APP.entry_from_issue(i_old, now=now, gate="ABSENT")["dedup_key"]
    # 持锁期间在 _atomic_write_json 前设 barrier，触发 B set_status
    orig_atomic = APP._atomic_write_json
    entered = threading.Event(); release = threading.Event()
    def _blocking_write(path, payload):
        if not entered.is_set() and isinstance(payload, dict) and any(
                e.get("method") == "new_method" for e in (payload.get("entries") or [])):
            entered.set()
            release.wait(5.0)
        return orig_atomic(path, payload)
    monkeypatch.setattr(APP, "_atomic_write_json", _blocking_write)
    res = {}
    def _writer_a():
        res["a"] = APP.persist_pool({"issues": [_issue(2, method="new_method")]},
                                    root=root, audit_dir_path=audit, now=now + 1)
    th_a = threading.Thread(target=_writer_a)
    th_a.start()
    assert entered.wait(3.0), "persist 未进入锁内写临界区"
    res_b = {}
    def _setter_b():
        res_b["b"] = APP.set_status(old_key, APP.STATUS_VERIFIED, root=root,
                                    audit_dir_path=audit, now=now + 1, note="并发确认")
    th_b = threading.Thread(target=_setter_b)
    th_b.start()
    time.sleep(0.08)
    release.set()
    th_a.join(5.0); th_b.join(5.0)
    assert not th_a.is_alive() and not th_b.is_alive()
    assert res["a"]["state"] == "ok" and res["a"]["added"] == 1
    assert res_b["b"].get("state") == "ok" and res_b["b"].get("changed") is True
    final = APP.load_pool(root, audit, now + 1)
    by_m = {e.get("method"): e for e in final["entries"]}
    assert "new_method" in by_m, "persist 新增条目丢失（被旧快照覆盖）"
    assert by_m["old_method"]["status"] == APP.STATUS_VERIFIED, "set_status 状态变更丢失"
    assert by_m["new_method"]["status"] == APP.STATUS_OPEN


def test_t4_slow_lock_free_preprocess_does_not_block_set_status(tmp_path, monkeypatch):
    root, audit = _paths(tmp_path)
    now = 1797744000.0
    _gate_stub(monkeypatch, "ABSENT")
    i_old = _issue(1, method="old_slow")
    APP.persist_pool({"issues": [i_old]}, root=root, audit_dir_path=audit, now=now)
    old_key = APP.entry_from_issue(i_old, now=now, gate="ABSENT")["dedup_key"]
    # 锁外预处理（gate 读取）人工耗时 0.5s；此时 set_status 不应被锁阻塞
    def _slow_gate():
        time.sleep(0.5)
        return "ABSENT"
    monkeypatch.setattr(APP, "_m349_gate_field", _slow_gate)
    res = {}
    def _persist_slow():
        res["p"] = APP.persist_pool({"issues": [_issue(2, method="new_slow")]},
                                    root=root, audit_dir_path=audit, now=now + 1)
    th = threading.Thread(target=_persist_slow)
    th.start()
    time.sleep(0.08)
    t0 = time.perf_counter()
    r = APP.set_status(old_key, APP.STATUS_CLAIMED, root=root, audit_dir_path=audit,
                       now=now + 1, note="锁外预处理期间更新")
    elapsed = time.perf_counter() - t0
    assert r.get("state") == "ok" and r.get("changed") is True
    assert elapsed < 0.30, f"set_status 被锁外预处理阻塞 {elapsed:.3f}s"
    lp = APP.load_pool(root, audit, now + 1)
    assert lp["state"] == "ok" and any(e.get("method") == "old_slow" for e in lp["entries"])
    th.join(5.0)
    assert not th.is_alive() and res["p"]["state"] == "ok"
    final = APP.load_pool(root, audit, now + 1)
    assert any(e.get("method") == "new_slow" for e in final["entries"])


def test_t5_result_equivalence_and_entry_fields(tmp_path, monkeypatch):
    root, audit = _paths(tmp_path)
    now = 1797744000.0
    _gate_stub(monkeypatch, "CLOSED")
    i1 = _issue(1, method="eq1")
    r1 = APP.persist_pool({"issues": [i1]}, root=root, audit_dir_path=audit, now=now)
    assert r1["state"] == "ok" and r1["added"] == 1 and r1["updated"] == 0
    # 第二轮：同 key 更新 + 新 key + 非法 severity
    report2 = {"issues": [
        _issue(1, method="eq1", severity="high"),
        _issue(2, method="eq2"),
        _issue(3, method="eq3", severity="error"),
    ]}
    r2 = APP.persist_pool(report2, root=root, audit_dir_path=audit, now=now + 5)
    for k in ("state", "added", "updated", "pruned", "severity_rejected",
              "total", "prev_state"):
        assert k in r2, k
    assert r2["state"] == "ok" and r2["updated"] == 1 and r2["added"] == 2
    assert r2["severity_rejected"] == 1 and r2["total"] == 3
    assert APP._status_counts(APP.load_pool(root, audit, now + 5)["entries"])[APP.STATUS_OPEN] == 3
    lp = APP.load_pool(root, audit, now + 5)
    assert lp["state"] == "ok" and len(lp["entries"]) == 3
    for e in lp["entries"]:
        for k in ("dedup_key", "status", "gate", "severity", "first_seen_ts", "last_seen_ts"):
            assert k in e, (k, e)
        assert e["gate"] == "CLOSED" and e["status"] == APP.STATUS_OPEN
    e1 = [e for e in lp["entries"] if e.get("method") == "eq1"][0]
    assert e1["first_seen_ts"] == now and e1["last_seen_ts"] == now + 5
    assert e1["severity"] == "high"
    # entry_from_issue 默认（不传 gate）在 gate 桩 CLOSED 下与显式 gate 结果一致
    a = APP.entry_from_issue(_issue(9), now=now)
    b = APP.entry_from_issue(_issue(9), now=now, gate="CLOSED")
    assert a == b and a["gate"] == "CLOSED"


def test_t6_serialized_contract_source_and_old_m356_contract():
    src = Path("nucleus/audit_problem_pool.py").read_text(encoding="utf-8")
    assert "_M356_POOL_LOCK" in src and "_m356_serialized" in src
    assert "def _m493399_pool_write_core(" in src
    assert "with _M356_POOL_LOCK:" in src
    assert "return _m493399_pool_write_core(" in src
    assert "def _m493399_persist_apply(" in src
    # 写核心内仍 load_pool 合并最新池 + 原子写 + 先指纹后丢池
    core = src.split("def _m493399_persist_apply(", 1)[1].split("\ndef persist_pool(", 1)[0]
    assert "_prev = load_pool(" in core
    assert "_atomic_write_json(" in core
    assert core.index("note_pool_fingerprint(") < core.index("detect_pool_loss(")
    # set_status/note_verify_feedback 仍装饰同一把锁
    for fn in ("set_status", "note_verify_feedback"):
        lines = src.splitlines()
        idx = next(i for i, l in enumerate(lines) if l.startswith(f"def {fn}("))
        assert lines[idx - 1].startswith("@_m356_serialized"), fn


def test_t7_real_consume_chain_alternating_20_no_deadlock(tmp_path, monkeypatch):
    from nucleus import audit_problem_pool_consumer as CON
    root, audit = _paths(tmp_path)
    now = 1797744000.0
    _gate_stub(monkeypatch, "ABSENT")
    pending = str(tmp_path / "pending_candidates.jsonl")
    claimed_total = 0
    for i in range(20):
        r = APP.persist_pool({"issues": [_issue(100 + i, method=f"t7_m{i}")]},
                             root=root, audit_dir_path=audit, now=now + i)
        assert r["state"] == "ok", (i, r)
        c = CON.consume_pool(limit=1, root=root, audit_dir_path=audit,
                             now=now + i, enable=True, pending_path=pending)
        assert c.get("state") in ("ok", "noop_pool_empty"), (i, c)
        claimed_total += int(c.get("claimed") or 0)
        lp = APP.load_pool(root, audit, now + i)
        assert lp["state"] == "ok" and lp["entries"], i
        assert not any(e.get("status") == APP.STATUS_OPEN for e in lp["entries"]), i
    assert claimed_total == 20
    final = APP.load_pool(root, audit, now + 19)
    assert final["state"] == "ok" and len(final["entries"]) >= 20
    assert any(e.get("status") == APP.STATUS_CLAIMED for e in final["entries"])
