# -*- coding: utf-8 -*-
"""493.481 A198-WP6 call_graph 增量与缓存瘦身（WP1–WP4）必测 T1–T14。

全部用例只在 pytest 自建 tmp 隔离目录运行：不写生产 data/、logs/，不删任何既有文件。
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

import importlib

import config

ac_mod = importlib.import_module("nucleus.self_awareness.AnalyzerCache")
cg_mod = importlib.import_module("nucleus.self_awareness.CallGraphAnalyzer")
sa_mod = importlib.import_module("nucleus.self_awareness.SelfAwarenessEngine")
us_mod = importlib.import_module("nucleus.self_awareness.unresolved_samples")
CallGraphAnalyzer = cg_mod.CallGraphAnalyzer
SelfAwarenessEngine = sa_mod.SelfAwarenessEngine

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PKG_FILES = {
    "pkg/__init__.py": "",
    "pkg/a.py": ("from pkg import b\n\n"
                 "def fa(x):\n    return b.fb(x)\n\n"
                 "def fa2():\n    return 1\n\n"
                 "def miss():\n    return unknown_thing()\n"),
    "pkg/b.py": ("from pkg import c\n\n"
                 "def fb(x):\n    return c.fc(x)\n\n"
                 "def unused_b():\n    return 2\n"),
    "pkg/c.py": ("def fc(x):\n    return x + 1\n\n"
                 "def fc2():\n    return 3\n"),
}


def _write_project(root: Path, files: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in (files or _PKG_FILES).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def _install_fake_dump(monkeypatch, project_root: Path, counter: list):
    def _fake_dump(self, graph=None, *a, **k):
        d = project_root / "data" / "call_graph"
        d.mkdir(parents=True, exist_ok=True)
        counter[0] += 1
        p = d / ("graph_20270101_%06d.json" % counter[0])
        stats = dict((graph or {}).get("stats") or {}) if isinstance(graph, dict) else {}
        p.write_text(json.dumps({"nodes": [], "edges": [], "stats": stats}),
                     encoding="utf-8")
        return str(p)
    monkeypatch.setattr(cg_mod.CallGraphAnalyzer, "dump_graph_snapshot", _fake_dump)


def _small_cache_for(tmp_path: Path):
    return ac_mod.AnalyzerCache(path=str(tmp_path / "analyzer_cache.json"),
                                ttl_sec=3600.0)


def test_t1_config_defaults():
    assert config.M49480_PASS2_MODULE_SIG is False
    assert config.M49480_CALL_GRAPH_SINGLE_FLIGHT is False
    assert config.M49480_CALL_GRAPH_RESULT_TTL_SEC == 0
    assert config.M49480_STRUCT_CHANGE_DIRTY_ONLY is False
    assert config.M49480_CACHE_BYTES_OBSERVE is False
    assert config.M49480_DUMP_HEALTH_SPLIT_OBSERVE is False
    assert config.M49480_SAMPLES_COMPACT is False
    assert config.ENABLE_M49468_ENGINE_CANCEL is False
    assert config.M493120_PASS2_CACHE_MAX_ENTRIES == 200000
    assert config.A127_ASYNC_OPEN_URL_PERCENT == 0
    assert config.M49478_D13_SHADOW is True
    for _n in ("M49478_CLARIFY_FOLLOWUP_GUARD", "M49478_CONCEPT_FRAGMENT_GUARD",
               "M49478_SELF_STATUS_REAL", "M49478_VERSION_HEAD_DIRECT"):
        assert getattr(config, _n) is False


def test_t2_all_off_old_behavior(tmp_path, monkeypatch):
    root = _write_project(tmp_path / "proj")
    monkeypatch.setattr(sa_mod, "get_analyzer_cache", lambda: _small_cache_for(tmp_path))
    ca = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
    g = ca.analyze_sharded(parallel=1)
    stats = g["stats"]
    assert "cache_bytes" not in stats
    assert "cache_entries_total" not in stats
    assert "miss_by_module" not in stats
    cpath = root / "data" / "call_graph" / "pass2_cache.json"
    assert cpath.is_file()
    cache_doc = json.loads(cpath.read_text(encoding="utf-8"))
    assert set(cache_doc.keys()) == {"sig", "entries"}
    assert "sig_map" not in cache_doc
    cg_dir = root / "data" / "call_graph"
    snaps = sorted(p.name for p in cg_dir.glob("unresolved_samples_*.jsonl"))
    fulls = sorted(p.name for p in cg_dir.glob("unresolved_full_*.jsonl"))
    assert snaps and fulls
    snap_first = json.loads((cg_dir / snaps[-1]).read_text(encoding="utf-8").splitlines()[0])
    assert "_meta" not in snap_first
    full_first = json.loads((cg_dir / fulls[-1]).read_text(encoding="utf-8").splitlines()[0])
    assert full_first["_meta"]["_schema"] == "unresolved_full/v1"
    assert not (cg_dir / ".dirty").exists()
    # analyzer_runs 旧字段集
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(ac_mod, "_runs_dir", lambda: str(runs_dir))
    eng = SelfAwarenessEngine(timeout_sec=10)
    eng._analyzers = []
    eng.register_analyzer("call_graph", lambda _e: {"graph_stats": {"shards": 0}},
                          "call_graph_health", replace=True)
    eng.run_all_analyses(scope="call_graph")
    rows = [json.loads(x) for x in (runs_dir / "analyzer_runs.jsonl")
            .read_text(encoding="utf-8").splitlines() if x.strip()]
    assert rows and rows[-1]["name"] == "call_graph"
    assert set(rows[-1].keys()) == {"ts", "date", "name", "elapsed_ms", "shards",
                                    "cache_hit", "ok", "field", "timeout_sec", "status"}
    assert "dump_ms" not in rows[-1] and "health_ms" not in rows[-1]
    # structure_change 开关关：立即建图（旧路径）
    calls = {"n": 0}
    eng2 = SelfAwarenessEngine(timeout_sec=10)
    eng2._m49481_project_root = str(root)
    eng2._analyzers = []

    def _integrate_old(*a, **k):
        calls["n"] += 1
        return {"graph_dump": "", "graph_stats": {"shards": 0}}
    monkeypatch.setattr(eng2, "integrate_call_graph", _integrate_old)
    res = eng2._on_structure_changed({"payload": {"changed_files": ["pkg/a.py"],
                                                 "changed_count": 1}})
    assert calls["n"] == 1
    assert res["status"] == "rescan_empty" or res["status"] == "rescanned"
    assert not (root / "data" / "call_graph" / ".dirty").exists()


def _make_wp1_project(root: Path) -> Path:
    files = {
        "pkg/__init__.py": "",
        "pkg/util.py": "def ping():\n    return 1\n",
    }
    tlines = ["from pkg import util"]
    for i in range(6):
        tlines.append("def own%d():\n    return util.ping()" % i)
    tlines.append("def helper():\n    return 1")
    tlines.append("def helper2():\n    return 2")
    files["pkg/target.py"] = "\n".join(tlines) + "\n"
    for i in range(20):
        lines = ["from pkg import util"]
        if i == 0:
            lines.insert(0, "from pkg import target")
        for j in range(20):
            if i == 0 and j == 0:
                lines.append("def h2():\n    return target.helper2()")
            else:
                lines.append("def f%d():\n    return util.ping()" % j)
        files["pkg/m%02d.py" % i] = "\n".join(lines) + "\n"
    return _write_project(root, files)


def test_t3_wp1_module_sig_and_invalidation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    root = _make_wp1_project(tmp_path / "proj")
    cpath = root / "data" / "call_graph" / "pass2_cache.json"

    def _run():
        ca = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
        return ca.analyze_sharded(parallel=1)

    g1 = _run()
    st1 = g1["stats"]
    assert st1["pass2_cache_miss"] > 0
    d1 = json.loads(cpath.read_text(encoding="utf-8"))
    assert isinstance(d1.get("sig_map"), dict) and d1["sig_map"]
    entries1 = len(d1["entries"])
    assert entries1 == st1["pass2_cache_entries"] == 406
    sig_target_1 = d1["sig_map"]["pkg.target"]
    sig_m00_1 = d1["sig_map"]["pkg.m00"]
    sig_m01_1 = d1["sig_map"]["pkg.m01"]

    g2 = _run()
    st2 = g2["stats"]
    assert st2["pass2_cache_miss"] == 0
    assert st2["pass2_cache_hit"] == 406

    # 仅改一个模块一个 def（改名，未引用）：target sig 变，其它模块 sig 不变
    tp = root / "pkg" / "target.py"
    tp.write_text(tp.read_text(encoding="utf-8").replace(
        "def helper():", "def helper_renamed():"), encoding="utf-8")
    g3 = _run()
    st3 = g3["stats"]
    assert 0 < st3["pass2_cache_miss"] < entries1 * 0.10
    d3 = json.loads(cpath.read_text(encoding="utf-8"))
    assert d3["sig_map"]["pkg.target"] != sig_target_1
    assert d3["sig_map"]["pkg.m00"] == sig_m00_1
    assert d3["sig_map"]["pkg.m01"] == sig_m01_1
    assert st3["pass2_cache_hit"] == 400

    # 删一个被引用的 def：引用方 m00 与 target 条目必须失效，其余模块保留命中
    tp.write_text(tp.read_text(encoding="utf-8").replace(
        "def helper2():\n    return 2\n", ""), encoding="utf-8")
    g4 = _run()
    st4 = g4["stats"]
    assert 0 < st4["pass2_cache_miss"] < entries1 * 0.10
    assert st4["pass2_cache_hit"] == 380
    assert st4["pass2_cache_miss"] >= 20
    assert st4["unresolved_calls"] + st4["external_calls"] >= 1
    d4 = json.loads(cpath.read_text(encoding="utf-8"))
    assert d4["sig_map"]["pkg.m00"] != sig_m00_1
    assert d4["sig_map"]["pkg.m01"] == sig_m01_1


def test_t4_wp1_negative_tolerance_and_abort(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    root = _write_project(tmp_path / "proj")
    cpath = root / "data" / "call_graph" / "pass2_cache.json"
    cpath.parent.mkdir(parents=True, exist_ok=True)

    def _run(root_dir=root):
        ca = CallGraphAnalyzer(project_root=str(root_dir), scan_dirs=["pkg"])
        return ca.analyze_sharded(parallel=1)

    # 旧格式无 sig_map ⇒ 一次冷跑不报错并改写合法文件
    cpath.write_text(json.dumps({"sig": "legacy", "entries": {}}), encoding="utf-8")
    g = _run()
    assert g["stats"]["total_files"] > 0
    d = json.loads(cpath.read_text(encoding="utf-8"))
    assert isinstance(d.get("sig_map"), dict) and isinstance(d.get("entries"), dict)

    # 坏 JSON ⇒ 不抛、整表失效、建图正常并改写合法文件
    cpath.write_text("{", encoding="utf-8")
    g = _run()
    assert g["stats"]["pass2_cache_miss"] > 0
    d = json.loads(cpath.read_text(encoding="utf-8"))
    assert isinstance(d.get("sig_map"), dict)

    # sig_map 某模块不一致 + 畸形 key ⇒ 只丢该模块，其余保留
    d["sig_map"]["pkg.b"] = "0" * 16
    d["entries"]["malformed-no-pipe"] = ["x", "y"]
    cpath.write_text(json.dumps(d), encoding="utf-8")
    g = _run()
    assert g["stats"]["pass2_cache_hit"] >= 1
    assert g["stats"]["pass2_cache_miss"] >= 1
    d2 = json.loads(cpath.read_text(encoding="utf-8"))
    assert "malformed-no-pipe" not in d2["entries"]

    # os.replace 抛 OSError ⇒ 旧 cache 保留、建图仍返回、有可见 WARNING 日志
    before_bytes = cpath.read_bytes()
    real_replace = cg_mod.os.replace

    def _boom(*a, **k):
        raise OSError("simulated replace failure")
    monkeypatch.setattr(cg_mod.os, "replace", _boom)
    with caplog.at_level("WARNING"):
        g = _run()
    monkeypatch.setattr(cg_mod.os, "replace", real_replace)
    assert g["stats"]["total_files"] > 0
    assert cpath.read_bytes() == before_bytes
    assert any("493.481" in r.getMessage() and "pass2" in r.getMessage()
               for r in caplog.records)

    # abort 中途（第 5000 条后）⇒ 不写 cache/样本/半截 graph
    big_root = tmp_path / "big"
    body = ["".join("def f%d():\n    return m%d()\n" % (i, i)
                    for i in range(5001))]
    _write_project(big_root, {"pkg/__init__.py": "", "pkg/big.py": body[0]})

    class _CounterAbort:
        def __init__(self, trigger):
            self.trigger = trigger
            self.n = 0

        @property
        def aborted(self):
            self.n += 1
            return self.n >= self.trigger

    tok = _CounterAbort(4)
    ca = CallGraphAnalyzer(project_root=str(big_root), scan_dirs=["pkg"])
    with pytest.raises(cg_mod._AnalyzerAborted):
        ca.analyze(abort=tok)
    cg_dir = big_root / "data" / "call_graph"
    assert not (cg_dir / "pass2_cache.json").exists()
    assert not list(cg_dir.glob("unresolved_samples_*.jsonl")) if cg_dir.exists() else True
    assert not list(cg_dir.glob("graph_*.json")) if cg_dir.exists() else True


def test_t5_analyze_equals_sharded(tmp_path, monkeypatch):
    for flag in (False, True):
        monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", flag)
        root = _write_project(tmp_path / ("proj_%s" % flag))
        c1 = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
        g1 = c1.analyze()
        c2 = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
        g2 = c2.analyze_sharded(parallel=1)
        e1 = sorted((e["caller"], e["callee"], e["count"], e["kind"])
                    for e in g1["edges"])
        e2 = sorted((e["caller"], e["callee"], e["count"], e["kind"])
                    for e in g2["edges"])
        assert e1 == e2
        assert len(e1) > 0


def test_t6_wp2_single_flight(tmp_path, monkeypatch):
    root = _write_project(tmp_path / "proj")
    cache = _small_cache_for(tmp_path)
    monkeypatch.setattr(sa_mod, "get_analyzer_cache", lambda: cache)
    dump_counter = [0]
    _install_fake_dump(monkeypatch, root, dump_counter)
    orig = CallGraphAnalyzer.analyze_sharded

    def _slow(self, *a, **kw):
        time.sleep(0.15)
        return orig(self, *a, **kw)
    monkeypatch.setattr(CallGraphAnalyzer, "analyze_sharded", _slow)

    # 1) 新开关 True、旧 cancel False：单飞生效，第二个返回 busy，只 1 份图
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_SINGLE_FLIGHT", True)
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    eng = SelfAwarenessEngine(timeout_sec=10)
    eng._analyzers = []
    res = {}
    th = threading.Thread(target=lambda: res.setdefault(
        "first", eng.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])))
    th.start()
    time.sleep(0.04)
    second = eng.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    th.join(timeout=10)
    assert second == {"status": "busy"}
    assert isinstance(res.get("first"), dict) and res["first"].get("status") != "busy"
    assert dump_counter[0] == 1
    third = eng.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert isinstance(third, dict) and third.get("status") != "busy"
    assert dump_counter[0] == 2
    # abort 语义仍只受旧开关控制：cancel False 时 aborted token 不影响
    class _Tok:
        aborted = True
    r_ignored = eng.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"],
                                         abort=_Tok())
    assert isinstance(r_ignored, dict) and r_ignored.get("status") not in ("cancelled", "busy")

    # 2) 开关 False 且旧 cancel False：无单飞（并发都不 busy）
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_SINGLE_FLIGHT", False)
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    eng2 = SelfAwarenessEngine(timeout_sec=10)
    eng2._analyzers = []
    dump_counter[0] = 0
    out = []
    ts = [threading.Thread(target=lambda: out.append(
        eng2.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])))
        for _ in range(2)]
    for t in ts:
        t.start()
    time.sleep(0.03)
    out.append(eng2.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"]))
    for t in ts:
        t.join(timeout=10)
    assert len(out) == 3
    assert all(isinstance(x, dict) and x.get("status") != "busy" for x in out)
    assert dump_counter[0] == 3

    # 3) 旧 ENABLE_M49468_ENGINE_CANCEL=True：单飞旧行为保留；abort 生效
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_SINGLE_FLIGHT", False)
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", True)
    eng3 = SelfAwarenessEngine(timeout_sec=10)
    eng3._analyzers = []
    dump_counter[0] = 0
    res3 = {}
    th3 = threading.Thread(target=lambda: res3.setdefault(
        "first", eng3.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])))
    th3.start()
    time.sleep(0.04)
    sec3 = eng3.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    th3.join(timeout=10)
    assert sec3 == {"status": "busy"}
    assert dump_counter[0] == 1
    r_cancel = eng3.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"],
                                         abort=_Tok())
    assert r_cancel == {"status": "cancelled"}


def test_t7_busy_caller_and_wp2b_ttl(tmp_path, monkeypatch, caplog):
    # 调用点证据：main.py 注册 lazy lambda；busy 在 run_all_analyses 记跳过不记失败/不告警
    main_txt = (_REPO_ROOT / "main.py").read_text(encoding="utf-8")
    assert '"call_graph", lambda _e: _e.integrate_call_graph()' in main_txt
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(ac_mod, "_runs_dir", lambda: str(runs_dir))
    eng = SelfAwarenessEngine(timeout_sec=10)
    eng._analyzers = []
    eng.register_analyzer("call_graph", lambda _e: {"status": "busy"},
                          "call_graph_health", replace=True)
    with caplog.at_level("WARNING"):
        prof = eng.run_all_analyses(scope="call_graph")
    assert prof.call_graph_health == {}
    assert eng._last_run["call_graph"]["status"] == "busy"
    row = json.loads((runs_dir / "analyzer_runs.jsonl")
                     .read_text(encoding="utf-8").splitlines()[-1])
    assert row["name"] == "call_graph" and row["ok"] is True
    assert row["status"] == "busy"
    assert not any("执行失败" in r.getMessage() or "超时" in r.getMessage()
                   for r in caplog.records)
    # tick 侧：busy 按跳过，不更新 rescan 计数/不记失败
    monkeypatch.setattr(sa_mod, "get_self_awareness_engine", lambda: eng)
    monkeypatch.setattr(eng, "integrate_call_graph", lambda *a, **k: {"status": "busy"})
    eng._analyzers = []
    r_tick = sa_mod.rebuild_graph_snapshot(now=time.time() + 99999, force=True)
    assert r_tick["status"] == "busy"
    eng._m311_last_rescan_ts = 0.0
    r_chg = eng._on_structure_changed({"payload": {"changed_count": 1}})
    assert r_chg == {"status": "busy"}
    assert eng._m311_rescan_count == 0

    # WP2b：TTL>0 窗口内复用，不新增 graph 文件；busy/失败不缓存；TTL=0 不复用
    root = _write_project(tmp_path / "proj")
    cache = _small_cache_for(tmp_path)
    monkeypatch.setattr(sa_mod, "get_analyzer_cache", lambda: cache)
    dump_counter = [0]
    _install_fake_dump(monkeypatch, root, dump_counter)
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_RESULT_TTL_SEC", 60)
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_SINGLE_FLIGHT", False)
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    e_ttl = SelfAwarenessEngine(timeout_sec=10)
    e_ttl._analyzers = []
    h1 = e_ttl.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    h2 = e_ttl.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert dump_counter[0] == 1
    assert h1.get("graph_dump") == h2.get("graph_dump")
    assert h2.get("graph_stats")

    # TTL=0 不复用
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_RESULT_TTL_SEC", 0)
    dump_counter[0] = 0
    e0 = SelfAwarenessEngine(timeout_sec=10)
    e0._analyzers = []
    e0.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    e0.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert dump_counter[0] == 2

    # TTL 到期后重新建图
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_RESULT_TTL_SEC", 0.05)
    dump_counter[0] = 0
    e_exp = SelfAwarenessEngine(timeout_sec=10)
    e_exp._analyzers = []
    e_exp.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    time.sleep(0.12)
    e_exp.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert dump_counter[0] == 2

    # 失败不缓存
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_RESULT_TTL_SEC", 60)
    orig_health = CallGraphAnalyzer.analyze_health
    fail = {"on": True}

    def _maybe_fail(self, *a, **k):
        if fail["on"]:
            raise RuntimeError("simulated health failure")
        return orig_health(self, *a, **k)
    monkeypatch.setattr(CallGraphAnalyzer, "analyze_health", _maybe_fail)
    dump_counter[0] = 0
    e_fail = SelfAwarenessEngine(timeout_sec=10)
    e_fail._analyzers = []
    r_fail = e_fail.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert r_fail == {}
    fail["on"] = False
    r_ok = e_fail.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert r_ok and r_ok.get("graph_dump")
    assert dump_counter[0] == 1

    # busy 结果不缓存
    monkeypatch.setattr(CallGraphAnalyzer, "analyze_health", orig_health)
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_SINGLE_FLIGHT", True)
    orig_sh = CallGraphAnalyzer.analyze_sharded

    def _slow2(self, *a, **kw):
        time.sleep(0.15)
        return orig_sh(self, *a, **kw)
    monkeypatch.setattr(CallGraphAnalyzer, "analyze_sharded", _slow2)
    dump_counter[0] = 0
    e_busy = SelfAwarenessEngine(timeout_sec=10)
    e_busy._analyzers = []
    resb = {}
    thb = threading.Thread(target=lambda: resb.setdefault(
        "h", e_busy.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])))
    thb.start()
    time.sleep(0.04)
    rb = e_busy.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    thb.join(timeout=10)
    assert rb == {"status": "busy"}
    r3 = e_busy.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"])
    assert dump_counter[0] == 1
    assert r3.get("graph_dump") == resb["h"].get("graph_dump")


def test_t8_wp3_dirty_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49480_STRUCT_CHANGE_DIRTY_ONLY", True)
    monkeypatch.setattr(config, "M49480_CALL_GRAPH_SINGLE_FLIGHT", False)
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    root = tmp_path / "proj"
    (root / "data" / "call_graph").mkdir(parents=True)
    eng = SelfAwarenessEngine(timeout_sec=10)
    eng._analyzers = []
    eng._m49481_project_root = str(root)
    monkeypatch.setattr(sa_mod, "get_self_awareness_engine", lambda: eng)
    calls = {"n": 0}
    graph_counter = [0]

    def _fake_integrate(*a, **k):
        calls["n"] += 1
        graph_counter[0] += 1
        d = root / "data" / "call_graph"
        p = d / ("graph_20270101_%06d.json" % graph_counter[0])
        p.write_text(json.dumps({"nodes": [], "edges": [], "stats": {}}),
                     encoding="utf-8")
        return {"graph_dump": str(p), "graph_stats": {"total_calls": 0}}
    monkeypatch.setattr(eng, "integrate_call_graph", _fake_integrate)
    payload = {
        "changed_files": ["a%d.py" % i for i in range(60)],
        "added": ["new.py"],
        "removed": [],
        "changed_count": 60, "added_count": 1, "removed_count": 0,
    }
    res = eng._on_structure_changed({"payload": payload})
    assert res["status"] == "dirty_marked"
    assert calls["n"] == 0
    assert graph_counter[0] == 0
    dpath = root / "data" / "call_graph" / ".dirty"
    assert dpath.is_file()
    doc = json.loads(dpath.read_text(encoding="utf-8"))
    assert isinstance(doc["ts"], (int, float))
    assert isinstance(doc["changed_paths"], list)
    assert len(doc["changed_paths"]) <= 50
    assert doc["count"] == 61
    # 下一 tick：建 1 份并删标记
    r1 = sa_mod.rebuild_graph_snapshot(now=time.time() + 1, force=True)
    assert r1["status"] == "rebuilt"
    assert graph_counter[0] == 1
    assert not dpath.exists()

    # 建图失败：保留标记
    eng._m311_last_rescan_ts = 0.0
    res2 = eng._on_structure_changed({"payload": {"changed_files": ["x.py"],
                                                  "changed_count": 1}})
    assert res2["status"] == "dirty_marked"
    assert dpath.is_file()
    monkeypatch.setattr(eng, "integrate_call_graph",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r2 = sa_mod.rebuild_graph_snapshot(now=time.time() + 2, force=True)
    assert r2["status"] == "error"
    assert dpath.is_file()
    assert graph_counter[0] == 1
    # 恢复后下轮清掉
    monkeypatch.setattr(eng, "integrate_call_graph", _fake_integrate)
    r3 = sa_mod.rebuild_graph_snapshot(now=time.time() + 3, force=True)
    assert r3["status"] == "rebuilt"
    assert graph_counter[0] == 2
    assert not dpath.exists()
    # 无标记时 tick 跳过建图
    r4 = sa_mod.rebuild_graph_snapshot(now=time.time() + 4, force=True)
    assert r4["status"] == "skipped_no_dirty"
    assert graph_counter[0] == 2

    # 开关关：旧立即建图路径不变；遗留 .dirty 忽略且不删
    monkeypatch.setattr(config, "M49480_STRUCT_CHANGE_DIRTY_ONLY", False)
    root2 = tmp_path / "proj2"
    (root2 / "data" / "call_graph").mkdir(parents=True)
    old_dirty = root2 / "data" / "call_graph" / ".dirty"
    old_dirty.write_text("{\"ts\": 1}", encoding="utf-8")
    eng2 = SelfAwarenessEngine(timeout_sec=10)
    eng2._analyzers = []
    eng2._m49481_project_root = str(root2)
    old_calls = {"n": 0}

    def _integrate_off(*a, **k):
        old_calls["n"] += 1
        return {"graph_dump": "", "graph_stats": {}}
    monkeypatch.setattr(eng2, "integrate_call_graph", _integrate_off)
    monkeypatch.setattr(sa_mod, "get_self_awareness_engine", lambda: eng2)
    eng2._m311_last_rescan_ts = 0.0
    r_off = eng2._on_structure_changed({"payload": {"changed_count": 1}})
    assert old_calls["n"] == 1
    assert r_off["status"] == "rescan_empty" or r_off["status"] == "rescanned"
    assert old_dirty.exists()
    r_tick_off = sa_mod.rebuild_graph_snapshot(now=time.time() + 99999, force=True)
    assert r_tick_off["status"] in ("empty", "rebuilt")
    assert old_dirty.exists()


def test_t9_wp4_cache_observe(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", False)
    monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", False)
    root = _write_project(tmp_path / "proj")
    ca = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
    g0 = ca.analyze_sharded(parallel=1)
    assert not ({"cache_bytes", "cache_entries_total", "miss_by_module"}
                & set(g0["stats"].keys()))

    # 开：冷跑（新项目 + 新缓存）观测字段齐全
    monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", True)
    root2 = _write_project(tmp_path / "proj2")
    cache = _small_cache_for(tmp_path / "r2")
    (tmp_path / "r2").mkdir(parents=True, exist_ok=True)
    ca2 = CallGraphAnalyzer(project_root=str(root2), scan_dirs=["pkg"])
    g1 = ca2.analyze_sharded(parallel=1, cache=cache)
    st = g1["stats"]
    assert isinstance(st["cache_bytes"], int) and st["cache_bytes"] >= 0
    assert isinstance(st["cache_entries_total"], int)
    assert isinstance(st["miss_by_module"], dict)
    assert st["pass2_cache_miss"] > 0
    assert 0 < len(st["miss_by_module"]) <= 10
    assert all(isinstance(k, str) and isinstance(v, int)
               for k, v in st["miss_by_module"].items())
    assert sum(st["miss_by_module"].values()) <= st["pass2_cache_miss"]
    for k in st["miss_by_module"]:
        assert "/" not in k and "\\" not in k and str(tmp_path) not in k
    p2 = root2 / "data" / "call_graph" / "pass2_cache.json"
    acp = Path(cache._path)
    expected_bytes = p2.stat().st_size if p2.exists() else 0
    expected_bytes += acp.stat().st_size if acp.exists() else 0
    assert st["cache_bytes"] == expected_bytes
    d = json.loads(p2.read_text(encoding="utf-8"))
    assert st["cache_entries_total"] == len(d["entries"]) + cache.stats()["entries"]

    # 回滚关：键消失
    monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", False)
    ca3 = CallGraphAnalyzer(project_root=str(root2), scan_dirs=["pkg"])
    g2 = ca3.analyze_sharded(parallel=1, cache=cache)
    assert not ({"cache_bytes", "cache_entries_total", "miss_by_module"}
                & set(g2["stats"].keys()))


def test_t10_wp4_dump_health_split(tmp_path, monkeypatch):
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(ac_mod, "_runs_dir", lambda: str(runs_dir))
    root = _write_project(tmp_path / "proj")
    cache = _small_cache_for(tmp_path)
    monkeypatch.setattr(sa_mod, "get_analyzer_cache", lambda: cache)
    dump_counter = [0]
    _install_fake_dump(monkeypatch, root, dump_counter)
    monkeypatch.setattr(config, "M49480_DUMP_HEALTH_SPLIT_OBSERVE", False)

    def _run_engine():
        eng = SelfAwarenessEngine(timeout_sec=20)
        eng._analyzers = []
        eng.register_analyzer(
            "call_graph",
            lambda _e: _e.integrate_call_graph(project_root=str(root), scan_dirs=["pkg"]),
            "call_graph_health", replace=True)
        eng.run_all_analyses(scope="call_graph")
        rows = [json.loads(x) for x in (runs_dir / "analyzer_runs.jsonl")
                .read_text(encoding="utf-8").splitlines() if x.strip()]
        return [r for r in rows if r.get("name") == "call_graph"][-1]

    row0 = _run_engine()
    assert "dump_ms" not in row0 and "health_ms" not in row0
    base_keys = set(row0.keys())

    monkeypatch.setattr(config, "M49480_DUMP_HEALTH_SPLIT_OBSERVE", True)
    row1 = _run_engine()
    assert isinstance(row1.get("dump_ms"), (int, float)) and not isinstance(row1["dump_ms"], bool)
    assert isinstance(row1.get("health_ms"), (int, float)) and not isinstance(row1["health_ms"], bool)
    assert row1["dump_ms"] >= 0 and row1["health_ms"] >= 0
    assert set(row1.keys()) - {"dump_ms", "health_ms"} == base_keys
    assert row1["name"] == "call_graph" and row1["ok"] is True
    # graph_*.json 不出现 dump_ms / health_ms
    graph_files = sorted((root / "data" / "call_graph").glob("graph_*.json"))
    assert graph_files
    gdoc = json.loads(graph_files[-1].read_text(encoding="utf-8"))
    assert "dump_ms" not in gdoc
    assert "health_ms" not in gdoc
    assert "dump_ms" not in (gdoc.get("stats") or {})
    assert "health_ms" not in (gdoc.get("stats") or {})


def test_t11_wp4_samples_compact(tmp_path, monkeypatch):
    # 关：旧全量格式不变
    monkeypatch.setattr(config, "M49480_SAMPLES_COMPACT", False)
    root_off = tmp_path / "off"
    samples = [{"cat": "unknown", "parts": ["foo"],
                "file": "a.py", "line": 1, "call_expr": "foo"}]
    p_off = Path(us_mod.dump_samples(samples, str(root_off), cap=300000))
    assert p_off.is_file()
    first_snap = json.loads(p_off.read_text(encoding="utf-8").splitlines()[0])
    assert "_meta" not in first_snap
    fulls = sorted((root_off / "data" / "call_graph").glob("unresolved_full_*.jsonl"))
    full_meta = json.loads(fulls[-1].read_text(encoding="utf-8").splitlines()[0])["_meta"]
    assert full_meta["_schema"] == "unresolved_full/v1"
    assert full_meta["rows"] == 1

    # 开：120,000 条重复调用名样本
    monkeypatch.setattr(config, "M49480_SAMPLES_COMPACT", True)
    root_on = tmp_path / "on"
    cg_dir = root_on / "data" / "call_graph"
    cg_dir.mkdir(parents=True)
    keep_existing = cg_dir / "unresolved_samples_20990101_000000.jsonl"
    keep_existing.write_text("existing\n", encoding="utf-8")
    sentinel = cg_dir / "keep_existing_file.txt"
    sentinel.write_text("do-not-delete", encoding="utf-8")
    names = ["mod%d.fn%d" % (i % 5, i % 5) for i in range(5)]
    big = []
    for i in range(120000):
        nm = names[i % len(names)]
        big.append({"cat": "unknown", "parts": nm.split("."),
                    "file": "pkg/m%d.py" % (i % 5), "line": i,
                    "call_expr": nm})
    p_on = Path(us_mod.dump_samples(big, str(root_on), cap=300000))
    full_files = sorted(cg_dir.glob("unresolved_full_*.jsonl"))
    assert p_on.is_file() and full_files
    for fp in (p_on, full_files[-1]):
        assert fp.stat().st_size <= 5 * 1024 * 1024
        lines = fp.read_text(encoding="utf-8").splitlines()
        meta = json.loads(lines[0])["_meta"]
        assert meta["_schema"] == "unresolved_compact/v1"
        assert meta["schema"] == "compact"
        assert "rows" in meta and "groups" in meta and "truncated" in meta
        rows = [json.loads(x) for x in lines[1:]]
        assert rows
        total = 0
        for row in rows:
            assert set(row.keys()) == {"call_hash", "count", "samples"}
            assert isinstance(row["count"], int) and row["count"] > 0
            assert len(row["samples"]) <= 200
            for s in row["samples"]:
                assert set(s.keys()) >= {"cat", "file", "line", "call_expr"}
            total += row["count"]
        assert total == 120000
        assert meta["groups"] == len(rows)
        assert meta["rows"] == 120000
    assert keep_existing.is_file()
    assert sentinel.is_file()
    assert sentinel.read_text(encoding="utf-8") == "do-not-delete"


def test_t12_fail_open_and_no_leak(tmp_path, monkeypatch, caplog):
    root = _write_project(tmp_path / "proj")
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", True)
    cache = _small_cache_for(tmp_path)

    # 缓存读方法异常 ⇒ 冷跑不崩、有可见日志
    def _load_boom(self, *a, **k):
        raise RuntimeError("simulated cache load failure")
    with monkeypatch.context() as _m:
        _m.setattr(CallGraphAnalyzer, "_m119_load_resolve_cache", _load_boom)
        with caplog.at_level("WARNING"):
            g_read = CallGraphAnalyzer(
                project_root=str(root), scan_dirs=["pkg"]).analyze_sharded(
                parallel=1, cache=cache)
    assert g_read["stats"]["total_files"] > 0
    assert any("缓存读取异常" in r.getMessage() for r in caplog.records)

    # 缓存文件为目录导致读取 OSError ⇒ 冷跑不崩
    cpath = root / "data" / "call_graph" / "pass2_cache.json"
    cpath.parent.mkdir(parents=True, exist_ok=True)
    if cpath.exists():
        cpath.unlink()
    cpath.mkdir()
    ca = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
    g = ca.analyze_sharded(parallel=1, cache=cache)
    assert g["stats"]["total_files"] > 0
    cpath.rmdir()

    # 缓存写异常（save 方法抛异常）⇒ 建图仍返回
    def _save_boom(self, *a, **k):
        raise RuntimeError("simulated cache save failure")
    with monkeypatch.context() as _m:
        _m.setattr(CallGraphAnalyzer, "_m119_save_resolve_cache", _save_boom)
        with caplog.at_level("WARNING"):
            g2 = CallGraphAnalyzer(
                project_root=str(root), scan_dirs=["pkg"]).analyze_sharded(
                parallel=1, cache=cache)
    assert g2["stats"]["total_files"] > 0
    assert any("缓存写入异常" in r.getMessage() for r in caplog.records)

    # unresolved_samples 写异常 ⇒ 建图不崩、有可见日志
    with monkeypatch.context() as _m:
        _m.setattr(us_mod, "dump_samples",
                   lambda *a, **k: (_ for _ in ()).throw(RuntimeError("samples boom")))
        with caplog.at_level("WARNING"):
            g3 = CallGraphAnalyzer(
                project_root=str(root), scan_dirs=["pkg"]).analyze_sharded(
                parallel=1, cache=cache)
    assert g3["stats"]["total_files"] > 0
    assert any("未解析样本落盘失败" in r.getMessage() for r in caplog.records)

    # .dirty 写异常 fail-open
    monkeypatch.setattr(config, "M49480_STRUCT_CHANGE_DIRTY_ONLY", True)
    aio_mod = importlib.import_module("nucleus.data.atomic_io")

    def _aw_boom(*a, **k):
        raise RuntimeError("atomic write boom")
    eng = SelfAwarenessEngine(timeout_sec=10)
    eng._analyzers = []
    eng._m49481_project_root = str(tmp_path / "dirtyroot")
    with monkeypatch.context() as _m:
        _m.setattr(aio_mod, "atomic_write_json", _aw_boom)
        with caplog.at_level("WARNING"):
            r = eng._on_structure_changed({"payload": {"changed_files": ["a.py"],
                                                       "changed_count": 1}})
    assert r["status"] == "dirty_failed"
    assert any("写 .dirty 异常" in rec.getMessage() for rec in caplog.records)

    # 对外 stats 不泄露绝对路径/源码
    stats_txt = json.dumps(g["stats"], ensure_ascii=False)
    assert str(tmp_path) not in stats_txt
    assert "def " not in stats_txt
    assert all("/" not in k and "\\" not in k
               for k in g["stats"]["miss_by_module"].keys())


def test_t13_isolation_and_production_boundary(tmp_path):
    orphan = _REPO_ROOT / "data" / "call_graph" / "graph_20261030_175907.json.tmp"
    assert orphan.is_file() and orphan.stat().st_size > 0
    prod_log = _REPO_ROOT / "logs" / "pytest.log"
    if prod_log.is_file():
        txt = prod_log.read_text(encoding="utf-8", errors="ignore")
        assert "493.481" not in txt
        assert "test_m49481_call_graph_wp6" not in txt
    # 测试自己的 tmp 根不在仓库 data/logs 下
    rp = Path(os.path.realpath(str(tmp_path)))
    for sub in ("data", "logs"):
        prod = Path(os.path.realpath(str(_REPO_ROOT / sub)))
        assert rp != prod and prod not in rp.parents


def test_t14_perf_and_metrics(tmp_path, monkeypatch):
    # 构建设备副本：从仓库复制 nucleus 源码子集到 tmp（绝不碰生产）
    proj = tmp_path / "proj"
    (proj / "nucleus").mkdir(parents=True)
    copied = 0
    for rel in ("nucleus/self_awareness", "nucleus/data"):
        src = _REPO_ROOT / rel
        dst = proj / rel
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            copied += len(list(dst.rglob("*.py")))
    for py in (_REPO_ROOT / "nucleus").glob("*.py"):
        shutil.copy2(py, proj / "nucleus" / py.name)
        copied += 1
    assert copied >= 20
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", False)
    cache = ac_mod.AnalyzerCache(path=str(tmp_path / "ac_perf.json"), ttl_sec=3600.0)

    def _run(observe=False):
        monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", observe)
        ca = CallGraphAnalyzer(project_root=str(proj), scan_dirs=["nucleus"])
        t0 = time.perf_counter()
        g = ca.analyze_sharded(parallel=2, cache=cache)
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return g["stats"], wall_ms

    st_cold, wall_cold = _run(False)
    assert st_cold["pass2_cache_miss"] > 0
    entries_total = int(st_cold["pass2_cache_entries"])
    assert entries_total > 0
    st_warm, _ = _run(False)
    assert st_warm["pass2_cache_miss"] == 0
    cache.save()

    # 仅改一个 def（改函数体内常量/注释）后再跑
    target = proj / "nucleus" / "self_awareness" / "unresolved_samples.py"
    txt = target.read_text(encoding="utf-8")
    assert "def _normalize(row: Any) -> dict:" in txt
    target.write_text(
        txt.replace("def _normalize(row: Any) -> dict:",
                    "def _normalize(row: Any) -> dict:\n    # wp1-perf-def-change", 1),
        encoding="utf-8")
    st_mod, wall_mod = _run(True)
    assert st_mod["pass2_cache_miss"] > 0
    assert st_mod["pass2_cache_miss"] < entries_total * 0.10, (
        st_mod["pass2_cache_miss"], entries_total)
    assert st_mod["elapsed_ms"] <= 8000, st_mod["elapsed_ms"]
    assert isinstance(st_mod["cache_bytes"], int) and st_mod["cache_bytes"] >= 0
    assert st_mod["cache_entries_total"] >= entries_total
    print("\n[T14] files=%d entries_cold=%d miss_modified=%d ratio=%.4f "
          "cold_elapsed_ms=%.2f modified_elapsed_ms=%.2f wall_mod=%.2f "
          "cache_bytes=%d cache_entries_total=%d"
          % (copied, entries_total, st_mod["pass2_cache_miss"],
             st_mod["pass2_cache_miss"] / max(1, entries_total),
             st_cold["elapsed_ms"], st_mod["elapsed_ms"], wall_mod,
             st_mod["cache_bytes"], st_mod["cache_entries_total"]))

def test_t15_same_name_cross_module_isolation(tmp_path, monkeypatch):
    """★493.481 补正 P0-1：跨模块同名 def 只影响真实引用方，不按裸名全局牵连。"""
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    root = tmp_path / "proj"
    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": (
            "class A:\n"
            "    def get(self, k):\n"
            "        return 1\n\n"
            "def get(k):\n"
            "    return 11\n"
        ),
        "pkg/b.py": (
            "class B:\n"
            "    def get(self, k):\n"
            "        return 2\n\n"
            "def get(k):\n"
            "    return 22\n"
        ),
        "pkg/m1.py": (
            "from pkg.a import A, get as aget\n\n"
            "def use_cls(obj: A):\n"
            "    return obj.get('x')\n\n"
            "def use_fn():\n"
            "    return aget('x')\n"
        ),
        "pkg/m2.py": (
            "from pkg.b import B, get as bget\n\n"
            "def use_cls(obj: B):\n"
            "    return obj.get('x')\n\n"
            "def use_fn():\n"
            "    return bget('x')\n"
        ),
        "pkg/watcher.py": (
            "def get():\n"
            "    return 99\n\n"
            "def unrelated():\n"
            "    return 1\n"
        ),
    }
    _write_project(root, files)
    cpath = root / "data" / "call_graph" / "pass2_cache.json"

    def _run():
        ca = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
        return ca.analyze_sharded(parallel=1)

    g1 = _run()
    d1 = json.loads(cpath.read_text(encoding="utf-8"))
    sig1 = d1["sig_map"]
    assert {"pkg.a", "pkg.b", "pkg.m1", "pkg.m2", "pkg.watcher"} <= set(sig1)
    assert g1["stats"]["pass2_cache_entries"] >= 4

    bp = root / "pkg" / "b.py"
    bp.write_text(bp.read_text(encoding="utf-8").replace(
        "class B:\n    def get(self, k):",
        "class B:\n    def get_mut(self, k):"), encoding="utf-8")
    g2 = _run()
    d2 = json.loads(cpath.read_text(encoding="utf-8"))
    sig2 = d2["sig_map"]
    assert sig2["pkg.m1"] == sig1["pkg.m1"]
    assert sig2["pkg.watcher"] == sig1["pkg.watcher"]
    assert sig2["pkg.a"] == sig1["pkg.a"]
    assert sig2["pkg.b"] != sig1["pkg.b"]
    assert sig2["pkg.m2"] != sig1["pkg.m2"]
    assert g2["stats"]["pass2_cache_hit"] >= 2
    assert g2["stats"]["pass2_cache_miss"] >= 2

    # 删除 b 的模块级同名函数 get：只有引用它的 m2 sig 变，m1/watcher 不变
    btxt = bp.read_text(encoding="utf-8")
    bp.write_text(btxt.replace("def get(k):\n    return 22\n", ""),
                  encoding="utf-8")
    g3 = _run()
    d3 = json.loads(cpath.read_text(encoding="utf-8"))
    sig3 = d3["sig_map"]
    assert sig3["pkg.m1"] == sig2["pkg.m1"]
    assert sig3["pkg.watcher"] == sig2["pkg.watcher"]
    assert sig3["pkg.m2"] != sig2["pkg.m2"]
    assert g3["stats"]["pass2_cache_hit"] >= 2
    assert g3["stats"]["pass2_cache_miss"] >= 2


def test_t16_nodef_module_warm_miss_zero(tmp_path, monkeypatch):
    """★493.481 补正 P0-2：无 def 只有顶层调用的模块进 sig_map，热跑 miss=0。"""
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    root = tmp_path / "proj"
    _write_project(root, {
        "pkg/__init__.py": "",
        "pkg/util.py": "def ping():\n    return 1\n",
        "pkg/topcall.py": ("from pkg.util import ping\n"
                           "RESULT = ping()\n"
                           "CONST = 3\n"),
    })
    cpath = root / "data" / "call_graph" / "pass2_cache.json"

    def _run():
        ca = CallGraphAnalyzer(project_root=str(root), scan_dirs=["pkg"])
        return ca.analyze_sharded(parallel=1)

    g1 = _run()
    d1 = json.loads(cpath.read_text(encoding="utf-8"))
    assert "pkg.topcall" in d1["sig_map"]
    e1 = [k for k in d1["entries"] if str(k).split("|")[1] == "pkg.topcall"]
    assert len(e1) >= 1
    assert g1["stats"]["pass2_cache_miss"] > 0

    g2 = _run()
    d2 = json.loads(cpath.read_text(encoding="utf-8"))
    assert g2["stats"]["pass2_cache_miss"] == 0
    assert g2["stats"]["pass2_cache_hit"] == g1["stats"]["total_calls"]
    assert d2["entries"] == d1["entries"]
    e2 = [k for k in d2["entries"] if str(k).split("|")[1] == "pkg.topcall"]
    assert e2 == e1


def test_t17_full_scale_rename_hard_gate(tmp_path, monkeypatch):
    """★493.481 补正：真实 559 文件扫描集副本硬闸（仅改 tmp，不碰生产）。"""
    monkeypatch.setattr(config, "M49480_PASS2_MODULE_SIG", True)
    monkeypatch.setattr(config, "M49480_CACHE_BYTES_OBSERVE", False)
    proj = tmp_path / "full"
    proj.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    for _rel in ("nucleus", "organs", "functions", "base", "utils",
                 "somatics", "hardware"):
        _src = _REPO_ROOT / _rel
        if _src.is_dir():
            shutil.copytree(_src, proj / _rel, ignore=ignore)
    for _fn in ("main.py", "config.py", "pulse_doctor.py"):
        if (_REPO_ROOT / _fn).is_file():
            shutil.copy2(_REPO_ROOT / _fn, proj / _fn)
    cache = ac_mod.AnalyzerCache(path=str(tmp_path / "ac.json"), ttl_sec=3600.0)

    def _run():
        ca = CallGraphAnalyzer(project_root=str(proj))
        return ca.analyze_sharded(parallel=2, cache=cache)

    g1 = _run()
    st1 = g1["stats"]
    assert st1["total_files"] >= 500
    cpath = proj / "data" / "call_graph" / "pass2_cache.json"
    d1 = json.loads(cpath.read_text(encoding="utf-8"))
    sig1 = d1["sig_map"]
    assert len(sig1) == st1["parsed_files"]
    prev_entries = len(d1["entries"])
    assert prev_entries > 0
    cache.save()
    g2 = _run()
    assert g2["stats"]["pass2_cache_miss"] == 0

    hq = proj / "nucleus" / "honest_quad.py"
    htxt = hq.read_text(encoding="utf-8")
    old_line = "    def get(self, key, default=None):"
    assert old_line in htxt
    hq.write_text(htxt.replace(old_line, "    def get_mut(self, key, default=None):", 1),
                  encoding="utf-8")
    g3 = _run()
    st3 = g3["stats"]
    d3 = json.loads(cpath.read_text(encoding="utf-8"))
    sig3 = d3["sig_map"]
    changed = sorted(m for m in set(sig1) | set(sig3)
                     if sig1.get(m) != sig3.get(m))
    assert "nucleus.honest_quad" in changed
    assert len(changed) <= 5, changed
    for _probe in ("base.BasePulseOrgan", "functions.chat.chat_service", "main"):
        assert _probe not in changed, (_probe, changed)
    ratio = st3["pass2_cache_miss"] / max(1, prev_entries)
    assert ratio < 0.10, (st3["pass2_cache_miss"], prev_entries, changed)
    g4 = _run()
    assert g4["stats"]["pass2_cache_miss"] == 0
    print("\n[T17] files=%d calls=%d entries=%d warm_miss=%d changed=%s "
          "miss=%d ratio=%.6f cold_ms=%.2f mod_ms=%.2f warm_ms=%.2f"
          % (st1["total_files"], st1["total_calls"], prev_entries,
             g2["stats"]["pass2_cache_miss"], changed,
             st3["pass2_cache_miss"], ratio, st1["elapsed_ms"],
             st3["elapsed_ms"], g2["stats"]["elapsed_ms"]))
