# -*- coding: utf-8 -*-
"""★493.472 A196 WP5/WP6 单测（全部 tmp_path，不写生产 data/logs）。"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import types

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.self_index import learned_alias as LA


def test_wp5_learned_alias_abs_path_legacy_and_off(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    # conftest 会话隔离会把模块常量改成绝对沙箱路径；本用例测的是原相对常量 + ABS_PATH 切换
    monkeypatch.setattr(LA, "_OVERLAY_PATH", os.path.join("data", "self_index", "learned_alias_overlay.json"))
    monkeypatch.setattr(LA, "_VETO_PATH", os.path.join("data", "self_index", "alias_veto.json"))
    # 关 ABS_PATH：旧相对路径逐字
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", False)
    r_off, w_off = LA._m49472_overlay_paths()
    assert r_off == LA._OVERLAY_PATH and w_off == LA._OVERLAY_PATH
    # 开 ABS_PATH：写读都走项目根绝对路径
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", True)
    monkeypatch.setattr(LA, "_M49472_ROOT", str(tmp_path / "proj"))
    ov = {"version": 1, "updated_at": "", "aliases": {"q": {"organ": "肝"}}, "meta": {}}
    LA.save_overlay(dict(ov))
    abs_path = tmp_path / "proj" / "data" / "self_index" / "learned_alias_overlay.json"
    assert abs_path.is_file()
    loaded = LA.load_overlay()
    assert loaded["aliases"]["q"]["organ"] == "肝"
    # 旧相对文件存在、新绝对不存在 ⇒ 优先读旧文件并 WARNING，不删除/不双写
    legacy_dir = tmp_path / "cwd"
    (legacy_dir / "data" / "self_index").mkdir(parents=True)
    legacy_file = legacy_dir / "data" / "self_index" / "learned_alias_overlay.json"
    legacy_file.write_text(json.dumps({
        "version": 1, "updated_at": "", "aliases": {"legacy": {"organ": "胃"}},
        "meta": {}}), encoding="utf-8")
    monkeypatch.chdir(legacy_dir)
    monkeypatch.setattr(LA, "_M49472_ROOT", str(tmp_path / "proj_new"))
    with caplog.at_level(logging.WARNING):
        old_loaded = LA.load_overlay()
    assert old_loaded["aliases"]["legacy"]["organ"] == "胃"
    assert legacy_file.is_file()  # 不自动删除
    new_file = tmp_path / "proj_new" / "data" / "self_index" / "learned_alias_overlay.json"
    assert not new_file.exists()  # 不静默双写
    # 写时落新绝对路径
    LA.save_overlay(dict(old_loaded))
    assert new_file.is_file() and legacy_file.is_file()
    # veto 同口径写读 + 原子写有效 JSON
    LA.save_veto({"version": 1, "vetoes": [{"q": "x"}]})
    vp = tmp_path / "proj_new" / "data" / "self_index" / "alias_veto.json"
    assert json.load(open(vp, encoding="utf-8"))["vetoes"][0]["q"] == "x"
    assert not list(vp.parent.glob("*.tmp*"))


def test_wp5_kidney_frozen_abs_and_atomic(monkeypatch, tmp_path, caplog):
    from organs.body.PulseKidney import PulseKidney
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", True)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(config, "M49470_FSYNC_TELEMETRY", False)
    k = object.__new__(PulseKidney)
    k._m49472_project_root = str(tmp_path / "proj")
    node = types.SimpleNamespace(node_id="n1", space_path="/a", trust_score=50.0,
                                 activation_count=1, created_at=time.time(),
                                 value="hello")
    # 旧相对目录存在 ⇒ 有迁移 WARNING
    old_dir = tmp_path / "cwd" / "data" / "reports" / "l1_fossil"
    old_dir.mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "cwd")
    with caplog.at_level(logging.WARNING):
        p = k._m49472_dump_frozen([node])
    assert p == str(tmp_path / "proj" / "data" / "reports" / "l1_fossil" / "frozen_latest.json")
    doc = json.load(open(p, encoding="utf-8"))
    assert doc["count"] == 1 and doc["nodes"][0]["node_id"] == "n1"
    assert any("WP5" in (r.getMessage() or "") for r in caplog.records)
    assert not list(tmp_path.joinpath(
        "proj", "data", "reports", "l1_fossil").glob("*.tmp*"))
    # 关 ABS_PATH：旧相对路径（落到 cwd）
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", False)
    p2 = k._m49472_dump_frozen([node])
    assert p2 == os.path.join("data", "reports", "l1_fossil", "frozen_latest.json")
    assert (tmp_path / "cwd" / p2).is_file()


def test_wp6_analyzer_prune_append_race_and_empty(monkeypatch, tmp_path):
    import nucleus.self_awareness.AnalyzerCache as AC
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    monkeypatch.setattr(AC, "_runs_dir", lambda: str(runs_dir))
    monkeypatch.setattr(config, "ENABLE_M49470_OBS_ATOMIC", True)
    monkeypatch.setattr(config, "M49470_FSYNC_TELEMETRY", False)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    fp = runs_dir / "analyzer_runs.jsonl"
    old_date = time.strftime("%Y%m%d", time.localtime(time.time() - 60 * 86400))
    new_date = time.strftime("%Y%m%d", time.localtime(time.time()))
    with open(fp, "w", encoding="utf-8") as f:
        for i in range(5):
            f.write(json.dumps({"ts": 1, "date": old_date, "name": f"old{i}"}) + "\n")
        for i in range(5):
            f.write(json.dumps({"ts": 2, "date": new_date, "name": f"new{i}"}) + "\n")
    # 并发追加 + prune：追加行 0 丢失
    stop = {"done": False}

    def _writer():
        for i in range(30):
            AC.log_analyzer_run("race", 1.0, extra={"cid": f"cid-{i}"})
        stop["done"] = True

    t = threading.Thread(target=_writer)
    t.start()
    AC.prune_analyzer_runs(keep_days=30)
    t.join()
    lines = [json.loads(x) for x in open(fp, encoding="utf-8") if x.strip()]
    cids = {r.get("cid") for r in lines if r.get("cid")}
    assert len(cids) == 30
    # 旧日期行已清
    assert all(r.get("date") == new_date for r in lines)
    # 空文件 trim 不崩
    fp2 = runs_dir / "empty.jsonl"
    fp2.write_text("", encoding="utf-8")
    assert AC.prune_analyzer_runs(keep_days=30) == 0
    # prune 中异常：账本仍可解析（不写半文件）
    with open(fp, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": 3, "date": old_date, "name": "oldx"}) + "\n")
    import nucleus.data.atomic_io as AIO
    monkeypatch.setattr(AIO, "atomic_write_text",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("prune boom")))
    AC.prune_analyzer_runs(keep_days=30)
    json.load(open(fp, encoding="utf-8")) if False else None
    lines2 = [json.loads(x) for x in open(fp, encoding="utf-8") if x.strip()]
    assert isinstance(lines2, list)


def test_wp6_pulse_tracer_trim_and_concurrent_append(monkeypatch, tmp_path):
    import utils.pulse_tracer as PT
    monkeypatch.setattr(config, "ENABLE_M49470_OBS_ATOMIC", True)
    monkeypatch.setattr(config, "ENABLE_M49470_TRACER_TRIM_LOCK", True)
    monkeypatch.setattr(config, "M49470_FSYNC_TELEMETRY", False)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(PT, "_pair_file_cap", lambda: 10)
    monkeypatch.setattr(PT, "_pair_trim_low_water", lambda: 5)
    monkeypatch.setattr(PT, "_pair_trim_by_lines_on", lambda: True)
    monkeypatch.setattr(PT, "_backup_pair_file", lambda p: "")
    p = tmp_path / "pulse_pairs_20261229.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for i in range(20):
            f.write(json.dumps({"correlation_id": f"c{i}"}) + "\n")
    PT._trim_pair_file(str(p))
    lines = [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]
    assert len(lines) == 5
    assert [x["correlation_id"] for x in lines] == [f"c{i}" for i in range(15, 20)]
    # 空文件 trim 不崩
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    PT._trim_pair_file(str(empty))
    assert empty.stat().st_size == 0
    # replace 持续失败：不丢旧数据，不留半文件
    p2 = tmp_path / "p2.jsonl"
    with open(p2, "w", encoding="utf-8") as f:
        for i in range(20):
            f.write(json.dumps({"correlation_id": f"x{i}"}) + "\n")
    before = p2.read_text(encoding="utf-8")
    import utils.pulse_tracer as PT2
    monkeypatch.setattr(PT2.os, "replace",
                        lambda a, b: (_ for _ in ()).throw(OSError("replace fail")))
    monkeypatch.setattr(PT2.time, "sleep", lambda s: None)
    PT2._trim_pair_file(str(p2))
    monkeypatch.undo()
    assert p2.read_text(encoding="utf-8") == before
    assert not list(tmp_path.glob("p2.jsonl.tmp*"))


def test_wp6_budget_atomic_day_week_concurrent_and_fsync(monkeypatch, tmp_path):
    from nucleus.evolution import evolution_budget as EB
    monkeypatch.setattr(config, "ENABLE_M49470_OBS_ATOMIC", True)
    monkeypatch.setattr(config, "M49470_FSYNC_TELEMETRY", False)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    root = str(tmp_path)
    # 并发 day/week 更新不丢更新
    def _rec(n):
        for i in range(50):
            r = EB.record_cost(0.1, ts=1700000000.0 + i, project_root=root,
                               model="m", basis="priced", origin="evolution_task")
            assert r.get("ok"), r
    t1 = threading.Thread(target=_rec, args=(1,))
    t2 = threading.Thread(target=_rec, args=(2,))
    t1.start(); t2.start(); t1.join(); t2.join()
    d = EB.load_budget(project_root=root)
    assert d["day"]["calls"] == 100 and d["week"]["calls"] == 100
    assert abs(d["day"]["used"] - 10.0) < 1e-6
    bp = tmp_path / "data" / "evolution" / "evolution_budget.json"
    assert bp.is_file()
    assert not (tmp_path / "data" / "evolution" / "evolution_budget.json.tmp335").exists()
    # WinError32 重试成功
    import nucleus.data.atomic_io as AIO
    real = os.replace
    cnt = {"n": 0}
    def _flaky(src, dst):
        if str(dst).endswith("evolution_budget.json") and cnt["n"] < 2:
            cnt["n"] += 1
            raise PermissionError(13, "WinError 32")
        return real(src, dst)
    monkeypatch.setattr(AIO.os, "replace", _flaky)
    EB.save_budget(d, project_root=root)
    monkeypatch.undo()
    assert cnt["n"] == 2
    assert EB.load_budget(project_root=root)["day"]["calls"] == 100
    # 遥测 fsync 不调用；账本 fsync 必调用
    calls = {"fsync": 0}
    real_fsync = os.fsync
    def _count_fsync(fd):
        calls["fsync"] += 1
        return real_fsync(fd)
    monkeypatch.setattr(AIO.os, "fsync", _count_fsync)
    import nucleus.self_awareness.AnalyzerCache as AC
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(AC, "_runs_dir", lambda: str(runs))
    AC.log_analyzer_run("fsync_probe", 1.0)
    assert calls["fsync"] == 0  # 遥测默认不 fsync
    EB.save_budget(d, project_root=root)
    assert calls["fsync"] >= 1  # 账本必 fsync


def test_wp6_persist_step_trim_and_fsync(monkeypatch, tmp_path):
    from organs.core.PulseMetricsCollector import PulseMetricsCollector
    import nucleus.data.atomic_io as AIO
    monkeypatch.setattr(config, "ENABLE_M49470_OBS_ATOMIC", True)
    monkeypatch.setattr(config, "M49470_FSYNC_TELEMETRY", False)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    c = object.__new__(PulseMetricsCollector)
    p = tmp_path / "memory_step_trace.jsonl"
    c._m49472_step_trace_path = str(p)
    calls = {"fsync": 0}
    real = os.fsync
    monkeypatch.setattr(AIO.os, "fsync", lambda fd: (calls.__setitem__("fsync", calls["fsync"] + 1), real(fd))[1])
    for i in range(210):
        c._m49377_persist_step({"step_mb": i})
    lines = [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]
    assert len(lines) == 200
    assert lines[-1]["step_mb"] == 209
    assert calls["fsync"] == 0  # 遥测默认不 fsync
    assert not list(tmp_path.glob("memory_step_trace.jsonl.tmp*"))


# ================================================================ 补正 P1-1 / P1-2 / P2-2
def test_fix_p11_trim_lock_failure_does_not_fallback(monkeypatch, tmp_path):
    import utils.pulse_tracer as PT
    import nucleus.data.atomic_io as AIO
    from nucleus.data.atomic_io import LockTimeoutError
    monkeypatch.setattr(config, "ENABLE_M49470_TRACER_TRIM_LOCK", True)
    monkeypatch.setattr(config, "ENABLE_M49470_OBS_ATOMIC", True)
    monkeypatch.setattr(PT, "_pair_file_cap", lambda: 10)
    monkeypatch.setattr(PT, "_pair_trim_low_water", lambda: 5)
    monkeypatch.setattr(PT, "_pair_trim_by_lines_on", lambda: True)

    def _mk_file(name):
        p = tmp_path / name
        with open(p, "w", encoding="utf-8") as f:
            for i in range(20):
                f.write(json.dumps({"correlation_id": f"c{i}"}) + "\n")
        return p

    calls = {"n": 0}
    _orig_scan = PT._m435_tail_scan
    def _spy_scan(f, keep):
        calls["n"] += 1
        return _orig_scan(f, keep)
    monkeypatch.setattr(PT, "_m435_tail_scan", _spy_scan)

    # LockTimeoutError ⇒ 文件不变、locked 0 调用
    p1 = _mk_file("p1.jsonl")
    before = p1.read_text(encoding="utf-8")
    monkeypatch.setattr(AIO, "lock_for",
                        lambda *a, **k: (_ for _ in ()).throw(LockTimeoutError(str(p1), 3000)))
    assert PT._trim_pair_file(str(p1)) is None
    assert p1.read_text(encoding="utf-8") == before
    assert calls["n"] == 0

    # 普通 RuntimeError ⇒ 同样安全跳过
    monkeypatch.setattr(AIO, "lock_for",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("lock boom")))
    assert PT._trim_pair_file(str(p1)) is None
    assert p1.read_text(encoding="utf-8") == before
    assert calls["n"] == 0

    # 持锁期间 locked 函数抛异常 ⇒ 不第二次无锁调用，文件不变
    from contextlib import nullcontext
    monkeypatch.setattr(AIO, "lock_for", lambda *a, **k: nullcontext())
    calls2 = {"n": 0}
    def _boom(f, keep):
        calls2["n"] += 1
        raise RuntimeError("locked boom")
    monkeypatch.setattr(PT, "_m435_tail_scan", _boom)
    assert PT._trim_pair_file(str(p1)) is None
    assert calls2["n"] == 1
    assert p1.read_text(encoding="utf-8") == before


def _wp5_fake_kidney(tmp_path, monkeypatch, nodes=None):
    from organs.body.PulseKidney import PulseKidney
    kid = object.__new__(PulseKidney)
    kid._m49472_project_root = str(tmp_path / "proj")
    kid.l1_max_age_days = 30.0
    kid.node_pool = None
    kid.knowledge_tree = None
    kid._log = lambda *a, **k: None
    if nodes is None:
        nodes = [types.SimpleNamespace(
            node_id="n1", space_path="/综合/融合", value="某认知融合而成内容",
            trust_score=10.0, activation_count=1,
            created_at=time.time() - 40 * 86400.0,
            source_organ="肝", quality_flag="")]
    deleted = {"n": 0}
    class _Kal:
        def get_all_including_evicted(self):
            return list(nodes)
        def remove_node(self, nid, purge_cold_index=False):
            deleted["n"] += 1
            return True
    kid._kal = _Kal()
    return kid, deleted


def test_fix_p12_fusion_debris_backup_abs_atomic_and_failure(monkeypatch, tmp_path, caplog):
    import nucleus.data.atomic_io as AIO
    from organs.body import PulseKidney as PKmod
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    monkeypatch.setattr(config, "M49470_FSYNC_TELEMETRY", False)
    monkeypatch.setattr(config, "ENABLE_M49470_ATOMIC_IO", True)
    # ① ABS 开：写项目根目标目录，不在 CWD 相对目录；JSONL 每行可解析
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", True)
    cwd = tmp_path / "cwd_abs"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    PKmod._M49472_FUSION_LEGACY_WARNED.clear()
    kid, deleted = _wp5_fake_kidney(tmp_path, monkeypatch)
    n = kid._m207_purge_fusion_debris()
    assert n == 1 and deleted["n"] == 1
    new_dir = tmp_path / "proj" / "data" / "reports" / "l1_fossil"
    files = list(new_dir.glob("fusion_debris_deleted_*.jsonl"))
    assert len(files) == 1
    rows = [json.loads(x) for x in files[0].read_text(encoding="utf-8").splitlines() if x.strip()]
    assert rows and rows[0]["node_id"] == "n1"
    assert not (cwd / "data" / "reports" / "l1_fossil").exists()
    # ② ABS 关：写旧相对目录
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", False)
    cwd2 = tmp_path / "cwd_off"
    cwd2.mkdir()
    monkeypatch.chdir(cwd2)
    kid2, deleted2 = _wp5_fake_kidney(tmp_path, monkeypatch)
    assert kid2._m207_purge_fusion_debris() == 1
    old_dir = cwd2 / "data" / "reports" / "l1_fossil"
    assert list(old_dir.glob("fusion_debris_deleted_*.jsonl"))
    # ③ 写入异常：节点删除数 0，旧文件不损坏，无半文件
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", True)
    cwd3 = tmp_path / "cwd_fail"
    cwd3.mkdir()
    monkeypatch.chdir(cwd3)
    fdir = tmp_path / "proj" / "data" / "reports" / "l1_fossil"
    old_file = fdir / "fusion_debris_deleted_old.jsonl"
    old_file.write_text('{"ok": 1}\n', encoding="utf-8")
    monkeypatch.setattr(AIO, "atomic_write_text",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    kid3, deleted3 = _wp5_fake_kidney(tmp_path, monkeypatch)
    assert kid3._m207_purge_fusion_debris() == 0
    assert deleted3["n"] == 0
    assert old_file.read_text(encoding="utf-8") == '{"ok": 1}\n'
    monkeypatch.undo()
    # ④ 旧路径存在历史文件时 ABS 开：迁移 WARNING 仅一次，写新路径
    monkeypatch.setattr(config, "ENABLE_M49470_ABS_PATH", True)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    cwd4 = tmp_path / "cwd_legacy"
    (cwd4 / "data" / "reports" / "l1_fossil").mkdir(parents=True)
    (cwd4 / "data" / "reports" / "l1_fossil" / "fusion_debris_deleted_legacy.jsonl").write_text(
        '{"legacy": 1}\n', encoding="utf-8")
    monkeypatch.chdir(cwd4)
    PKmod._M49472_FUSION_LEGACY_WARNED.clear()
    new_root = tmp_path / "proj_legacy"
    kid4, _ = _wp5_fake_kidney(tmp_path, monkeypatch)
    kid4._m49472_project_root = str(new_root)
    with caplog.at_level(logging.WARNING):
        assert kid4._m207_purge_fusion_debris() == 1
        assert kid4._m207_purge_fusion_debris() == 1
    msgs = [r.getMessage() for r in caplog.records if "WP5" in (r.getMessage() or "")]
    assert len(msgs) == 1, msgs
    assert list((new_root / "data" / "reports" / "l1_fossil").glob("fusion_debris_deleted_*.jsonl"))
    assert (cwd4 / "data" / "reports" / "l1_fossil" / "fusion_debris_deleted_legacy.jsonl").is_file()


def test_fix_p22_persist_step_append_failure_no_trim(monkeypatch, tmp_path):
    from organs.core.PulseMetricsCollector import PulseMetricsCollector
    import nucleus.data.atomic_io as AIO
    monkeypatch.setattr(config, "ENABLE_M49470_OBS_ATOMIC", True)
    c = object.__new__(PulseMetricsCollector)
    logs = []
    c._log = lambda lvl, msg: logs.append(msg)
    p = tmp_path / "memory_step_trace.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for i in range(205):
            f.write(json.dumps({"step_mb": i}) + "\n")
    before = p.read_text(encoding="utf-8")
    monkeypatch.setattr(AIO, "atomic_append_line",
                        lambda *a, **k: AIO.WriteResult(False, str(p), None,
                                                        "simulated_fail", "", 0))
    c._m49472_step_trace_path = str(p)
    c._m49377_persist_step({"step_mb": 999})  # 不抛异常
    assert p.read_text(encoding="utf-8") == before  # 不误 trim
    assert logs and any("append" in str(m) and "失败" in str(m) for m in logs)
