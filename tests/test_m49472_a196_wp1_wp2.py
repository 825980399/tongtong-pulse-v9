# -*- coding: utf-8 -*-
"""★493.472 A196 WP1/WP2 单测（全部 tmp_path，不写生产 data/logs）。"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution import ParamPatchManager as PPM
from nucleus.evolution import ParamAnalysisReport as PAR
from nucleus.evolution import approval_bridge as AB


def _mk_patch(pid, param, val, old=None):
    return {"id": pid, "param": param, "new_value": val, "old_value": old,
            "reason": "test", "verified": True, "source": "unit"}


def test_wp1_apply_patch_concurrent_threads_two_params(monkeypatch, tmp_path):
    ov = str(tmp_path / "data" / "config_override.json")
    hist = str(tmp_path / "data" / "param_patch_history.json")
    monkeypatch.setattr(PPM, "_CONFIG_OVERRIDE_PATH", ov)
    monkeypatch.setattr(PPM, "_PATCH_HISTORY_PATH", hist)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(config, "M49470_CONFIG_OVERRIDE_ATOMIC", True, raising=False)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "log_config_change", lambda **k: None, raising=False)
    m1 = PPM.ParamPatchManager()
    m2 = PPM.ParamPatchManager()

    errs = []

    def _run(mgr, pid, param, n):
        for i in range(n):
            r = mgr.apply_patch(_mk_patch(f"{pid}-{i}", param, i))
            if not r.get("applied"):
                errs.append(r)

    t1 = threading.Thread(target=_run, args=(m1, "p1", "p1_key", 100))
    t2 = threading.Thread(target=_run, args=(m2, "p2", "p2_key", 100))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errs, errs[:3]
    data = json.load(open(ov, encoding="utf-8"))
    assert "p1_key" in data["RUNTIME_PARAMS"]
    assert "p2_key" in data["RUNTIME_PARAMS"]
    assert not os.path.exists(ov + ".tmp")
    assert not os.path.exists(hist + ".tmp")


def test_wp1_apply_rollback_concurrent_no_param_lost(monkeypatch, tmp_path):
    ov = str(tmp_path / "config_override.json")
    hist = str(tmp_path / "hist.json")
    monkeypatch.setattr(PPM, "_CONFIG_OVERRIDE_PATH", ov)
    monkeypatch.setattr(PPM, "_PATCH_HISTORY_PATH", hist)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "log_config_change", lambda **k: None, raising=False)
    m = PPM.ParamPatchManager()
    p1 = _mk_patch("p1", "k1", "v1", old=None)
    p2 = _mk_patch("p2", "k2", "v2", old=None)
    assert m.apply_patch(p1)["applied"] and m.apply_patch(p2)["applied"]
    p3 = _mk_patch("p3", "k3", "v3", old=None)
    barrier = threading.Barrier(2)

    def _do_apply():
        barrier.wait()
        m.apply_patch(p3)

    def _do_rollback():
        barrier.wait()
        m.rollback_patch(p1)

    t1 = threading.Thread(target=_do_apply)
    t2 = threading.Thread(target=_do_rollback)
    t1.start(); t2.start(); t1.join(); t2.join()
    data = json.load(open(ov, encoding="utf-8"))
    assert data["RUNTIME_PARAMS"].get("k2") == "v2"
    assert data["RUNTIME_PARAMS"].get("k3") == "v3"
    assert "k1" not in data["RUNTIME_PARAMS"]


def test_wp1_apply_preset_and_apply_patch_do_not_overwrite_each_other(
        monkeypatch, tmp_path):
    ov = str(tmp_path / "data" / "config_override.json")
    hist = str(tmp_path / "data" / "hist.json")
    monkeypatch.setattr(PPM, "_CONFIG_OVERRIDE_PATH", ov)
    monkeypatch.setattr(PPM, "_PATCH_HISTORY_PATH", hist)
    monkeypatch.setattr(PAR, "_PROJECT_ROOT", str(tmp_path))
    presets_file = str(tmp_path / "data" / "param_presets.json")
    monkeypatch.setattr(PAR.ParamPresets, "PRESETS_FILE", presets_file)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "log_config_change", lambda **k: None, raising=False)
    pp = PAR.ParamPresets()
    # apply_preset 与 apply_patch 交错执行，互不覆盖
    m = PPM.ParamPatchManager()
    for i in range(10):
        assert pp.apply_preset("balanced_mode")["success"] is True
        assert m.apply_patch(_mk_patch(f"p{i}", f"user_key_{i}", i))["applied"]
    data = json.load(open(ov, encoding="utf-8"))
    assert data.get("_last_preset_applied") == "balanced_mode"
    for i in range(10):
        assert data["RUNTIME_PARAMS"].get(f"user_key_{i}") == i
    assert "llm_timeout_seconds" in data["RUNTIME_PARAMS"]


def test_wp1_corrupt_override_archived_and_not_overwritten(
        monkeypatch, tmp_path, caplog):
    ov = str(tmp_path / "data" / "config_override.json")
    hist = str(tmp_path / "data" / "hist.json")
    os.makedirs(os.path.dirname(ov), exist_ok=True)
    bad = '{"RUNTIME_PARAMS": {"broken": '
    with open(ov, "w", encoding="utf-8") as f:
        f.write(bad)
    monkeypatch.setattr(PPM, "_CONFIG_OVERRIDE_PATH", ov)
    monkeypatch.setattr(PPM, "_PATCH_HISTORY_PATH", hist)
    monkeypatch.setattr(PPM.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "log_config_change", lambda **k: None, raising=False)
    m = PPM.ParamPatchManager()
    with caplog.at_level(logging.WARNING):
        r = m.apply_patch(_mk_patch("pbad", "k", 1))
    assert r["applied"] is False
    assert open(ov, encoding="utf-8").read() == bad  # 不把 {} 写回覆盖
    arch = list((tmp_path / "data" / "corrupted").glob("config_override.json.*.corrupt"))
    assert len(arch) == 1
    assert arch[0].read_text(encoding="utf-8") == bad


def test_wp1_switch_off_old_path(monkeypatch, tmp_path):
    ov = str(tmp_path / "config_override.json")
    hist = str(tmp_path / "hist.json")
    monkeypatch.setattr(PPM, "_CONFIG_OVERRIDE_PATH", ov)
    monkeypatch.setattr(PPM, "_PATCH_HISTORY_PATH", hist)
    monkeypatch.setattr(config, "ENABLE_M49470_CONFIG_OVERRIDE_ATOMIC", False)
    monkeypatch.setattr(PPM.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "log_config_change", lambda **k: None, raising=False)
    # 关开关时不走 atomic_io
    import nucleus.data.atomic_io as AIO
    monkeypatch.setattr(AIO, "atomic_update_json",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应走原子更新")))
    monkeypatch.setattr(AIO, "atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应走原子写")))
    m = PPM.ParamPatchManager()
    r = m.apply_patch(_mk_patch("p0", "oldpath", 7))
    assert r["applied"] is True
    assert json.load(open(ov, encoding="utf-8"))["RUNTIME_PARAMS"]["oldpath"] == 7


# ================================================================ WP2
def test_wp2_record_100_rows_parseable_and_failure_keeps_old(monkeypatch, tmp_path):
    root = str(tmp_path)
    for i in range(100):
        r = AB.record({"approved": bool(i % 2), "reason": f"r{i}", "gates": {}},
                      {"id": f"p{i}", "file": "tests/x.py", "method": "m"},
                      root=root)
        assert r["ok"] and r["rows"] == i + 1
        _p = os.path.join(root, AB.DECISION_REL)
        doc = json.load(open(_p, encoding="utf-8"))
        assert isinstance(doc, list) and len(doc) == i + 1
    # 模拟写中异常：原子写失败 → 旧文件仍可解析旧值
    import nucleus.data.atomic_io as AIO
    _orig = AIO.atomic_write_json
    monkeypatch.setattr(AIO, "atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    r = AB.record({"approved": True, "reason": "x", "gates": {}},
                  {"id": "pfail", "file": "tests/x.py", "method": "m"},
                  root=root)
    assert r["ok"] is False
    doc2 = json.load(open(os.path.join(root, AB.DECISION_REL), encoding="utf-8"))
    assert len(doc2) == 100
    monkeypatch.setattr(AIO, "atomic_write_json", _orig)


def test_wp2_p4_daily_cap_config_effective_and_fallback(monkeypatch):
    info = AB.daily_cap_info()
    assert info["effective"] == 3 and info["config_fallback"] is False
    assert info["code_default"] == 1
    assert AB.daily_cap() == 3
    monkeypatch.delattr(config, "M447_APPROVE_DAILY_CAP")
    info2 = AB.daily_cap_info()
    assert info2["effective"] == 1 and info2["config_fallback"] is True
    assert AB.daily_cap() == 1


def test_wp2_reserve_off_shadow_only(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49470_DAILY_CAP_RESERVE", False)
    monkeypatch.setattr(config, "M447_APPROVE_DAILY_CAP", 0)
    before = AB.daily_cap_reserve_stats()["would_reserve"]
    patch = {"id": "p-shadow", "risk_level": "低", "file": "tests/x.py"}
    out = AB.maybe_approve_scoped(patch, None, root=str(tmp_path), now=1700000000.0)
    assert out["blocked"] == "daily_cap" and out["approved"] is False
    assert AB.daily_cap_reserve_stats()["would_reserve"] == before + 1
    assert not os.path.exists(os.path.join(str(tmp_path), AB._M49472_RESERVE_REL))


def test_wp2_reserve_on_cap1_concurrent_five(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49470_DAILY_CAP_RESERVE", True)
    monkeypatch.setattr(config, "M447_APPROVE_DAILY_CAP", 1)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(AB, "note_approval_trace",
                        lambda *a, **k: True)
    # 避免自裁决/探针外部依赖
    monkeypatch.setattr(AB, "maybe_approve",
                        lambda patch, pm, **kw: {"approved": True, "status_written": True,
                                                 "reason": "ok", "gates": {}})
    import nucleus.evolution.self_verdict as SV
    monkeypatch.setattr(SV, "prepare", lambda p, **kw: {"admitted": False})
    import nucleus.evolution.problem_gone_probe as PGP
    monkeypatch.setattr(PGP, "backfill", lambda p: p)
    root = str(tmp_path)
    now = 1700000000.0
    barrier = threading.Barrier(5)

    def _call(i):
        patch = {"id": f"pc-{i}", "risk_level": "低", "file": "tests/x.py"}
        barrier.wait()
        return AB.maybe_approve_scoped(patch, None, root=root, now=now)

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        outs = list(ex.map(_call, range(5)))
    approved = [o for o in outs if o.get("approved")]
    assert len(approved) <= 1
    assert AB.approved_today(root, now=now) <= 1
    assert os.path.exists(os.path.join(root, AB._M49472_RESERVE_REL))


def test_wp2_reserve_idempotent_same_pid_ttl_and_trace_fail(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49470_DAILY_CAP_RESERVE", True)
    monkeypatch.setattr(config, "M447_APPROVE_DAILY_CAP", 3)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    root = str(tmp_path)
    now = 1700000000.0
    # 同 patch_id 重投 3 次只计 1 次
    r1 = AB.reserve_approval_slot("same-pid", root=root, now=now, cap=3)
    r2 = AB.reserve_approval_slot("same-pid", root=root, now=now + 1, cap=3)
    r3 = AB.reserve_approval_slot("same-pid", root=root, now=now + 2, cap=3)
    assert r1["ok"] and r2["ok"] and r3["ok"]
    assert r2["idempotent"] is True
    assert AB.daily_cap_reserve_stats()["reserved"] >= 1
    # 预留后模拟崩溃，TTL 到点回收
    root2 = str(tmp_path / "crash")
    r_crash = AB.reserve_approval_slot("crash-pid", root=root2, now=now, cap=1)
    assert r_crash["ok"] is True
    later = now + 301.0
    r_after = AB.reserve_approval_slot("new-pid", root=root2, now=later, cap=1)
    assert r_after["ok"] is True
    assert AB.daily_cap_reserve_stats()["expired_reclaimed"] >= 1
    # trace 写失败不得当放行
    monkeypatch.setattr(AB, "note_approval_trace", lambda *a, **k: False)
    monkeypatch.setattr(AB, "maybe_approve",
                        lambda patch, pm, **kw: {"approved": True, "status_written": True,
                                                 "reason": "ok", "gates": {}})
    import nucleus.evolution.self_verdict as SV
    monkeypatch.setattr(SV, "prepare", lambda p, **kw: {"admitted": False})
    import nucleus.evolution.problem_gone_probe as PGP
    monkeypatch.setattr(PGP, "backfill", lambda p: p)
    out = AB.maybe_approve_scoped(
        {"id": "tracefail", "risk_level": "低", "file": "tests/x.py"}, None,
        root=root, now=later + 10)
    assert out["approved"] is False
    assert out["blocked"] == "trace_write_failed"


def test_wp2_trace_daily_paths_cleanup_and_old_unchanged(monkeypatch, tmp_path):
    root = str(tmp_path)
    day1 = 1766937600.0  # 2025-12-29 local-ish
    import datetime
    d1 = datetime.datetime(2026, 12, 20, 12, 0, 0).timestamp()
    d2 = datetime.datetime(2026, 12, 29, 12, 0, 0).timestamp()
    # P2 关：旧单文件路径逐字
    monkeypatch.setattr(config, "ENABLE_M49470_APPROVAL_TRACE_DAILY", False)
    p_old = AB.approval_trace_path(root, now=d1)
    assert p_old == os.path.join(root, "data", "patches", "approval_trace.jsonl")
    assert AB.note_approval_trace({"id": "o1"}, {"gates": {}, "reason": "r"},
                                  approved=True, root=root, now=d1) is True
    assert os.path.isfile(p_old)
    # P2 开：按日文件 + 跨日切换
    monkeypatch.setattr(config, "ENABLE_M49470_APPROVAL_TRACE_DAILY", True)
    p1 = AB.approval_trace_path(root, now=d1)
    p2 = AB.approval_trace_path(root, now=d2)
    assert p1.endswith("approval_trace_20261220.jsonl")
    assert p2.endswith("approval_trace_20261229.jsonl")
    assert AB.note_approval_trace({"id": "d1"}, {"gates": {}, "reason": "r"},
                                  approved=True, root=root, now=d1) is True
    assert AB.note_approval_trace({"id": "d2"}, {"gates": {}, "reason": "r"},
                                  approved=True, root=root, now=d2) is True
    assert os.path.isfile(p1) and os.path.isfile(p2)
    assert AB.approved_today(root, now=d2) == 1
    # 保留清理：仅清本批按日旧文件，不删旧单文件
    removed = AB.prune_approval_trace_daily(root, keep_days=7, now=d2)
    assert removed == 1  # 20261220 超 14 天
    assert not os.path.exists(p1)
    assert os.path.isfile(p2)
    assert os.path.isfile(p_old)
