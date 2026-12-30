# -*- coding: utf-8 -*-
"""★493.476 地基收口1：WP-F 元数据180天+审计账本；A198-WP5 取消/单飞；A199-WP7 模型安全/口径。"""
from __future__ import annotations
import datetime
import hashlib
import json
import os
import sys
import threading
import time
import pytest
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
import config
from nucleus._silent_except import silent_exc
from nucleus.llm.call_recorder import LLMCallRecorder
from nucleus.knowledge import quality_discriminator as qd
from organs.body.PulseKidney import PulseKidney
def _mk_trace(base, prefix, day, content, age_days, now):
    os.makedirs(base, exist_ok=True)
    p = os.path.join(str(base), f"{prefix}_{day}.jsonl")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    ts = now - age_days * 86400.0
    os.utime(p, (ts, ts))
    return p
def _wf_env(tmp_path, monkeypatch, *, meta_enabled=True, dry_run=False):
    monkeypatch.setattr(config, "M49474_LLM_TRACE_META_ENABLED", meta_enabled)
    monkeypatch.setattr(config, "M49474_LLM_TRACE_META_RETENTION_DAYS", 180)
    monkeypatch.setattr(config, "M49474_LLM_TRACE_META_DIR", "data/llm_traces/_meta")
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "LLM_TRACE_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 30)
    monkeypatch.setattr(config, "M49474_LLM_TRACE_TRAINPAIR_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", bool(dry_run))
    ledger = tmp_path / "audit" / "cleanup_ledger.jsonl"
    monkeypatch.setattr(config, "M49474_CLEANUP_AUDIT_LEDGER", str(ledger))
    return ledger
def _ledger_rows(path):
    if not os.path.isfile(path):
        return []
    return [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
def test_wpf_meta_extract_verify_delete_ledger_and_stats(tmp_path, monkeypatch):
    now = time.time()
    ledger = _wf_env(tmp_path, monkeypatch, meta_enabled=True, dry_run=False)
    base = tmp_path / "traces"
    _marker = "PROMPT_SECRET_PII_493476"
    rows = [
        {"trace_id": "t1", "ts": now - 40 * 86400, "origin": "chat",
         "prompt": _marker, "response": "resp-secret", "error": "err-secret",
         "model": "m1", "tokens": 10, "status": "success",
         "correlation_id": "cid-1", "sanitize_enabled": True},
        {"trace_id": "t2", "ts": now - 39 * 86400, "origin": "chat",
         "prompt": _marker, "response": "r2", "model": "m1", "tokens": 5,
         "status": "success", "correlation_id": "cid-2"},
    ]
    day40 = (datetime.date.today() - datetime.timedelta(days=40)).strftime("%Y%m%d")
    src = _mk_trace(base, "calls", day40,
                    "\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + "\n",
                    40, now)
    new_src = _mk_trace(base, "calls",
                        datetime.date.today().strftime("%Y%m%d"),
                        json.dumps({"trace_id": "new", "prompt": "keep"}) + "\n",
                        1, now)
    rec = LLMCallRecorder(base_dir=str(base))
    rec._rotate(now)
    assert not os.path.exists(src), "校验通过后应删源"
    assert os.path.exists(new_src)
    meta = base / "_meta" / f"calls_meta_{day40}.jsonl"
    assert meta.is_file()
    lines = [json.loads(x) for x in meta.read_text(encoding="utf-8").splitlines()
             if x.strip()]
    assert len(lines) == 2
    for x in lines:
        for bad in ("prompt", "response", "error"):
            assert bad not in x
        assert "trace_id" in x and "ts" in x and "status" in x
    assert lines[0]["correlation_id"] == "cid-1"
    assert lines[0]["sanitize_enabled"] is True
    lrows = _ledger_rows(ledger)
    assert lrows and lrows[-1]["kind"] == "meta_extract"
    assert lrows[-1]["status"] == "success" and lrows[-1]["action"] == "extract_delete"
    for k in ("ts", "kind", "file_rel", "bytes", "lines", "sha256",
              "action", "status", "error", "retry"):
        assert k in lrows[-1]
    raw_ledger = open(ledger, encoding="utf-8").read()
    assert _marker not in raw_ledger and "resp-secret" not in raw_ledger
    assert _marker not in meta.read_text(encoding="utf-8")
    st = rec.stats()
    assert st["m49476_meta_cleanup"]["meta_enabled"] is True
    assert _marker not in json.dumps(st, ensure_ascii=False)
    assert rec._m49474_last_cleanup_audit["meta_extracted"] == 1
    # 幂等：同文件同 sha 已成功不重复记账
    _r = lrows[-1]
    _ret = rec._m49476_ledger_append(
        kind=_r["kind"], file_rel=_r["file_rel"], bytes_n=_r["bytes"],
        lines=_r["lines"], sha256=_r["sha256"], action=_r["action"],
        status="success")
    assert _ret["appended"] is False
    assert len(_ledger_rows(ledger)) == len(lrows)
def test_wpf_dry_run_meta_off_legacy_and_meta_dir_bounds(tmp_path, monkeypatch):
    now = time.time()
    ledger = _wf_env(tmp_path, monkeypatch, meta_enabled=True, dry_run=True)
    base = tmp_path / "traces"
    day_dry = (datetime.date.today() - datetime.timedelta(days=40)).strftime("%Y%m%d")
    src = _mk_trace(base, "calls", day_dry,
                    json.dumps({"trace_id": "d1", "prompt": "xx"}) + "\n",
                    40, now)
    rec = LLMCallRecorder(base_dir=str(base))
    rec._rotate(now)
    assert os.path.exists(src), "META 开 + dry_run 只计划不删"
    assert not (base / "_meta" / f"calls_meta_{day_dry}.jsonl").exists()
    lrows = _ledger_rows(ledger)
    assert lrows and lrows[-1]["action"] == "dry_run" and lrows[-1]["status"] == "dry_run"
    # META_ENABLED=False 保持 493.475 旧 calls 行为（非 dry-run 直接删）
    monkeypatch.setattr(config, "M49474_LLM_TRACE_META_ENABLED", False)
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", False)
    rec2 = LLMCallRecorder(base_dir=str(base))
    rec2._rotate(now)
    assert not os.path.exists(src)
    assert not (base / "_meta" / f"calls_meta_{day_dry}.jsonl").exists()
    # META_DIR 越界拒绝：不写越界目录、源保留
    outside = tmp_path / "outside_meta"
    monkeypatch.setattr(config, "M49474_LLM_TRACE_META_ENABLED", True)
    monkeypatch.setattr(config, "M49474_LLM_TRACE_META_DIR", str(outside))
    src2 = _mk_trace(base, "calls", "20260103",
                     json.dumps({"trace_id": "b1", "prompt": "x"}) + "\n",
                     40, now)
    rec3 = LLMCallRecorder(base_dir=str(base))
    rec3._rotate(now + 3600)
    assert os.path.exists(src2)
    assert not outside.exists()
def test_wpf_extract_failure_retry_max3_and_meta_trim_boundary(tmp_path, monkeypatch):
    now = time.time()
    ledger = _wf_env(tmp_path, monkeypatch, meta_enabled=True, dry_run=False)
    base = tmp_path / "traces"
    bad = _mk_trace(base, "calls", "20260104", "{not-json\n", 40, now)
    rec = LLMCallRecorder(base_dir=str(base))
    for i in range(4):
        rec._last_rotate_day = ""
        rec._rotate(now + i * 86400.0)
    assert os.path.exists(bad), "抽取失败源文件必须保留"
    assert not (base / "_meta" / "calls_meta_20260104.jsonl").exists()
    fails = [x for x in _ledger_rows(ledger)
             if x.get("kind") == "meta_extract" and x.get("status") == "failed"]
    assert fails and max(int(x.get("retry") or 0) for x in fails) == 3
    assert len(fails) == 4, f"初始+3次重试后不再重试: {len(fails)}"
    # 元数据 180 天裁剪边界：179 保留，180/181 删，当日跳过
    meta_dir = base / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.date(2026, 12, 30)
    days = {"20260704": 179, "20260703": 180, "20260702": 181, "20261230": 0}
    paths = {}
    for ds in days:
        p = meta_dir / f"calls_meta_{ds}.jsonl"
        p.write_text(json.dumps({"trace_id": ds}) + "\n", encoding="utf-8")
        paths[ds] = p
    _now = time.mktime((2026, 12, 30, 12, 0, 0, 0, 0, -1))
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", True)
    rec4 = LLMCallRecorder(base_dir=str(base))
    rec4._last_rotate_day = ""
    rec4._rotate(_now)
    assert all(p.exists() for p in paths.values()), "dry-run 元数据只记账不删"
    before_n = len(_ledger_rows(ledger))
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", False)
    rec5 = LLMCallRecorder(base_dir=str(base))
    rec5._last_rotate_day = ""
    rec5._rotate(_now)
    assert paths["20260704"].exists(), "179 天应保留"
    assert not paths["20260703"].exists(), "180 天应裁剪"
    assert not paths["20260702"].exists(), "181 天应裁剪"
    assert paths["20261230"].exists(), "当日文件必须跳过"
    assert len(_ledger_rows(ledger)) > before_n
def test_wpf_write_fail_retry_success_and_delete_fail(tmp_path, monkeypatch):
    now = time.time()
    ledger = _wf_env(tmp_path, monkeypatch, meta_enabled=True, dry_run=False)
    base = tmp_path / "traces"
    day40 = (datetime.date.today() - datetime.timedelta(days=40)).strftime("%Y%m%d")
    # 抽取写失败 mock（非路径越界）⇒ 源保留、账本 failed、无 meta
    src_w = _mk_trace(base, "calls", day40,
                      json.dumps({"trace_id": "w1", "prompt": "x"}) + "\n",
                      40, now)
    rec = LLMCallRecorder(base_dir=str(base))
    def _write_boom(*a, **k):
        raise OSError("meta write boom")
    monkeypatch.setattr(rec, "_m49476_extract_meta_file", _write_boom)
    rec._rotate(now)
    assert os.path.exists(src_w)
    assert not (base / "_meta" / f"calls_meta_{day40}.jsonl").exists()
    frows = [x for x in _ledger_rows(ledger) if x.get("status") == "failed"]
    assert frows and "meta write boom" in (frows[-1].get("error") or "")
    # 清理该失败条目影响：换新日期/文件，验证失败后重试成功清源 + retry 递增
    day41 = (datetime.date.today() - datetime.timedelta(days=41)).strftime("%Y%m%d")
    src_r = _mk_trace(base, "calls", day41,
                      json.dumps({"trace_id": "r1", "prompt": "y"}) + "\n",
                      41, now)
    rec2 = LLMCallRecorder(base_dir=str(base))
    _fail_once = {"n": 0}
    _real_extract = LLMCallRecorder._m49476_extract_meta_file
    def _flaky(self, src, meta_dir):
        _fail_once["n"] += 1
        if _fail_once["n"] == 1:
            raise OSError("flaky extract")
        return _real_extract(self, src, meta_dir)
    monkeypatch.setattr(rec2, "_m49476_extract_meta_file", _flaky.__get__(rec2, LLMCallRecorder))
    # 为排除剩余旧失败项重试干扰，新建独立 ledger
    ledger2 = tmp_path / "audit" / "ledger2.jsonl"
    monkeypatch.setattr(config, "M49474_CLEANUP_AUDIT_LEDGER", str(ledger2))
    rec3 = LLMCallRecorder(base_dir=str(base))
    monkeypatch.setattr(rec3, "_m49476_extract_meta_file", _flaky.__get__(rec3, LLMCallRecorder))
    rec3._last_rotate_day = ""
    rec3._rotate(now + 3600)
    assert os.path.exists(src_r), "首次抽取失败源保留"
    _l1 = _ledger_rows(ledger2)
    assert any(x.get("file_rel") == os.path.basename(src_r)
               and x.get("status") == "failed" and x.get("retry") == 0 for x in _l1)
    # 删除失败负例：重试抽取成功但删源失败 ⇒ 不得记 success，源保留可再重试
    orig_remove = os.remove
    def _rm_fail_once(p):
        if os.path.abspath(str(p)) == os.path.abspath(src_r):
            raise OSError("不能删")
        return orig_remove(p)
    monkeypatch.setattr("os.remove", _rm_fail_once)
    rec4 = LLMCallRecorder(base_dir=str(base))
    rec4._last_rotate_day = ""
    rec4._rotate(now + 2 * 3600)
    assert os.path.exists(src_r), "删除失败源必须保留"
    _l2 = _ledger_rows(ledger2)
    assert not any(x.get("file_rel") == os.path.basename(src_r)
                   and x.get("status") == "success" for x in _l2), "删除失败不得记 success"
    assert any(x.get("file_rel") == os.path.basename(src_r)
               and x.get("status") == "failed" and x.get("retry") == 1 for x in _l2)
    # 恢复删除：重试成功清源并记 success retry=2
    monkeypatch.setattr("os.remove", orig_remove)
    rec5 = LLMCallRecorder(base_dir=str(base))
    rec5._last_rotate_day = ""
    rec5._rotate(now + 3 * 3600)
    assert not os.path.exists(src_r)
    _l3 = _ledger_rows(ledger2)
    succ = [x for x in _l3 if x.get("file_rel") == os.path.basename(src_r)
            and x.get("status") == "success"]
    assert succ and succ[-1].get("retry") == 2
    assert (base / "_meta" / f"calls_meta_{day41}.jsonl").is_file()


def test_monitor_soft_injury_test_env_isolated(tmp_path, monkeypatch):
    import nucleus.soft_injury as si
    import nucleus._silent_except as se
    import hashlib
    prod = os.path.join(_ROOT, "data", "monitor")
    files = ["soft_injury_state.json", "soft_injuries.jsonl",
             "soft_injury_state.json.bak", "soft_injury_state.json.lock"]

    def _snap():
        out = {}
        for n in files:
            p = os.path.join(prod, n)
            if os.path.isfile(p):
                out[n] = (os.path.getsize(p), os.stat(p).st_mtime_ns,
                          hashlib.sha256(open(p, "rb").read()).hexdigest())
            else:
                out[n] = None
        return out

    before = _snap()
    monkeypatch.setattr(config, "ENABLE_M49388_SOFT_INJURY", True)
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True)
    se._M49390_SOFT_LAST.clear()
    _where = f"test.m49476.monitor_{time.time_ns()}"
    se.silent_exc(ValueError("monitor guard probe"), where=_where, level="warning")
    si.note_soft("test_m49476_open", "soft_observe", "probe-open")
    assert _snap() == before, "测试环境不得改动生产 data/monitor 四件套"
    assert os.path.realpath(si._rows_path()) != os.path.realpath(
        os.path.join(prod, "soft_injuries.jsonl"))
    _iso_rows = si._rows_path()
    assert os.path.isfile(_iso_rows), "测试环境软伤应落 tmp 沙箱"
    _txt = open(_iso_rows, encoding="utf-8").read()
    assert _where in _txt and "test_m49476_open" in _txt


def test_a198_wp5_engine_timeout_cancel_and_single_flight(tmp_path, monkeypatch):
    import importlib
    eng_mod = importlib.import_module("nucleus.self_awareness.SelfAwarenessEngine")
    SelfAwarenessEngine = eng_mod.SelfAwarenessEngine
    cg_mod = importlib.import_module("nucleus.self_awareness.CallGraphAnalyzer")
    from nucleus.self_awareness.AnalyzerCache import AnalyzerCache
    _cache_iso = AnalyzerCache(path=str(tmp_path / "ac.json"))
    monkeypatch.setattr(eng_mod, "get_analyzer_cache", lambda: _cache_iso)
    # 慢分析器 ≤0.5s 返回 timeout + 影子计数（直接 _run_with_timeout 计时口径）
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    e = SelfAwarenessEngine(timeout_sec=0.1)
    e._analyzers = []
    _t0 = time.perf_counter()
    _v, _err = e._run_with_timeout(
        "slow", lambda _e: (time.sleep(0.35) or {"x": 1}), 0.1)
    assert time.perf_counter() - _t0 < 0.5, "慢分析器应在超时预算内返回"
    assert _v is None and _err == "timeout"
    assert e.get_stats()["would_cancel"] >= 1
    time.sleep(0.45)
    assert len(e._live_threads) == 0 and e.get_stats()["live_threads"] == 0
    # 快分析器完成后 live_threads 归零
    _vf, _ef = e._run_with_timeout("fast", lambda _x: {"ok": 1}, 1.0)
    assert _ef is None and _vf == {"ok": 1}
    assert len(e._live_threads) == 0 and e.get_stats()["live_threads"] == 0
    # 慢 call_graph 超时：开关开 => 旧线程不写图/缓存/样本
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENABLE_CALL_GRAPH_ANALYSIS", True)
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", True)
    orig_sharded = cg_mod.CallGraphAnalyzer.analyze_sharded
    def _slow_sharded(self, *a, **kw):
        time.sleep(0.25)
        return orig_sharded(self, *a, **kw)
    monkeypatch.setattr(cg_mod.CallGraphAnalyzer, "analyze_sharded", _slow_sharded)
    dump_calls = []
    monkeypatch.setattr(cg_mod.CallGraphAnalyzer, "dump_graph_snapshot",
                        lambda self, *a, **k: (dump_calls.append(1) or "ok"))
    save_calls = []
    monkeypatch.setattr(cg_mod.CallGraphAnalyzer, "_m119_save_resolve_cache",
                        lambda self, *a, **k: save_calls.append(1))
    e2 = SelfAwarenessEngine(timeout_sec=0.08)
    _v2, _err2 = e2._run_with_timeout(
        "cg", lambda _e: _e.integrate_call_graph(
            project_root=str(tmp_path), scan_dirs=["pkg"]), 0.08)
    assert _err2 == "timeout"
    time.sleep(0.45)
    assert dump_calls == [], "取消后旧线程不得写调用图"
    assert save_calls == [], "取消后旧线程不得写 pass2 缓存"
    assert len(e2._live_threads) == 0 and e2.get_stats()["live_threads"] == 0
    # 关开关：旧线程写入保留
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    dump_calls.clear()
    save_calls.clear()
    e3 = SelfAwarenessEngine(timeout_sec=0.08)
    _v3, _err3 = e3._run_with_timeout(
        "cg", lambda _e: _e.integrate_call_graph(
            project_root=str(tmp_path), scan_dirs=["pkg"]), 0.08)
    assert _err3 == "timeout"
    time.sleep(0.45)
    assert len(dump_calls) >= 1, "开关关时旧写入应保留（影子不破回归）"
    # 单飞：默认关时并发两次均正常执行（不返回 busy）；开关开时第二次 busy 且落盘 1 份
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", False)
    def _gate_sharded(self, *a, **kw):
        time.sleep(0.12)
        return orig_sharded(self, *a, **kw)
    monkeypatch.setattr(cg_mod.CallGraphAnalyzer, "analyze_sharded", _gate_sharded)
    dump_calls.clear()
    monkeypatch.setattr(cg_mod.CallGraphAnalyzer, "dump_graph_snapshot",
                        lambda self, *a, **k: (dump_calls.append(1) or "ok"))
    e4 = SelfAwarenessEngine(timeout_sec=5)
    e4._analyzers = []
    _off_res = []
    _off_threads = [threading.Thread(target=lambda: _off_res.append(
        e4.integrate_call_graph(project_root=str(tmp_path), scan_dirs=["pkg"])))
        for _ in range(2)]
    # 并发启动（默认关不得单飞）
    for _t in _off_threads:
        _t.start()
    time.sleep(0.02)
    _off_res.append(e4.integrate_call_graph(project_root=str(tmp_path),
                                            scan_dirs=["pkg"]))
    for _t in _off_threads:
        _t.join(timeout=5)
    assert len(_off_res) == 3
    assert all(isinstance(_r, dict) and _r.get("status") != "busy" for _r in _off_res)
    assert len(dump_calls) == 3, dump_calls
    # 开关开：第二次并发返回 busy，落盘仅 1 份；结束后锁释放
    monkeypatch.setattr(config, "ENABLE_M49468_ENGINE_CANCEL", True)
    dump_calls.clear()
    e5 = SelfAwarenessEngine(timeout_sec=5)
    e5._analyzers = []
    res = {}
    th = threading.Thread(target=lambda: res.setdefault(
        "first", e5.integrate_call_graph(project_root=str(tmp_path),
                                         scan_dirs=["pkg"])))
    th.start()
    time.sleep(0.03)
    second = e5.integrate_call_graph(project_root=str(tmp_path), scan_dirs=["pkg"])
    th.join(timeout=5)
    assert second.get("status") == "busy"
    assert len(dump_calls) == 1, dump_calls
    assert isinstance(res.get("first"), dict)
    _third = e5.integrate_call_graph(project_root=str(tmp_path), scan_dirs=["pkg"])
    assert isinstance(_third, dict) and _third.get("status") != "busy", "finally 未释放单飞锁"


def test_a199_wp7_load_model_guard_and_offline_no_load(tmp_path, monkeypatch, caplog):
    model = tmp_path / "m.pkl"
    model.write_bytes(b"FAKE-MODEL-BYTES")
    digest = hashlib.sha256(b"FAKE-MODEL-BYTES").hexdigest()
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODEL_PATH", str(model))
    monkeypatch.setattr(config, "M49474_QUALITY_MODEL_MAX_MB", 16)
    import types as _types
    calls = []
    fake_joblib = _types.SimpleNamespace(load=lambda p: (calls.append(p) or "MODEL"))
    monkeypatch.setitem(sys.modules, "joblib", fake_joblib)
    # 缺 sidecar 拒绝（不调用 joblib.load）
    assert qd.load_model(str(model)) is None and calls == []
    # 正确 sidecar -> 允许加载
    (tmp_path / "m.pkl.sha256").write_text(digest + "  m.pkl\n", encoding="utf-8")
    assert qd.load_model(str(model)) == "MODEL" and len(calls) == 1
    # expected_sha256 不匹配拒绝
    assert qd.load_model(str(model), expected_sha256="0" * 64) is None
    assert len(calls) == 1
    # 越界路径拒绝
    outside = tmp_path / "outside"
    outside.mkdir()
    op = outside / "x.pkl"
    op.write_bytes(b"x")
    (outside / "x.pkl.sha256").write_text(
        hashlib.sha256(b"x").hexdigest() + "  x.pkl\n", encoding="utf-8")
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODEL_PATH", str(model))
    assert qd.load_model(str(op)) is None and len(calls) == 1
    # 大小上限拒绝
    assert qd.load_model(str(model), max_bytes=4) is None and len(calls) == 1
    # 符号链接（若可建）逃逸拒绝
    link = tmp_path / "link.pkl"
    try:
        os.symlink(op, link)
        (tmp_path / "link.pkl.sha256").write_text(
            hashlib.sha256(b"x").hexdigest() + "  link.pkl\n", encoding="utf-8")
        assert qd.load_model(str(link)) is None
    except OSError as _e_sym:
        silent_exc(_e_sym, where="test_m49476.symlink_skip", level="debug")
    # offline_eval 不加载 pkl：joblib.load 计数 0
    calls.clear()
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODE", "offline_eval")
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODEL_PATH", str(model))
    k = PulseKidney.__new__(PulseKidney)
    k.LOGS = []
    k._log = lambda lv, msg, *a: k.LOGS.append(str(msg))
    k._m224_last_full_ts = time.time()
    k._m224_shadow_pass([], [type("N", (), {"node_id": "n"})()])
    assert calls == [], "offline_eval 不得调用 joblib.load"
def test_a199_wp7_sample_count_threshold_and_reset(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODE", "shadow_only")
    starts = []
    class _FakeThread:
        def __init__(self, *a, **k):
            starts.append(1)
        def start(self):
            pass
    monkeypatch.setattr("threading.Thread", _FakeThread)
    k = PulseKidney.__new__(PulseKidney)
    k._log = lambda *a, **kw: None
    # 首轮仅初始化 last_full_ts，不触发、不产样本计数
    k._m224_maybe_retrain(500)
    assert k._m224_last_full_ts > 0 and starts == []
    assert not getattr(k, "_m224_new_samples", 0)
    k._m224_last_full_ts = time.time()
    k._m224_maybe_retrain(299)
    k._m224_maybe_retrain(200)
    assert k._m224_new_samples == 499 and starts == []
    k._m224_maybe_retrain(1)
    assert starts == [1] and k._m224_new_samples == 0
    # 300 + 200 = 500 触发一次并清零
    starts.clear()
    k._m224_last_full_ts = time.time()
    k._m224_new_samples = 0
    k._m224_maybe_retrain(300)
    assert starts == [] and k._m224_new_samples == 300
    k._m224_maybe_retrain(200)
    assert starts == [1] and k._m224_new_samples == 0
    # 24h 到期触发（样本不足也触发）并清零
    starts.clear()
    k._m224_last_full_ts = time.time() - 90000
    k._m224_new_samples = 12
    k._m224_maybe_retrain(1)
    assert starts == [1] and k._m224_new_samples == 0
    # 轮次 len(all_nodes) 累计（shadow_pass 传入批量大小）
    starts.clear()
    k2 = PulseKidney.__new__(PulseKidney)
    k2._log = lambda *a, **kw: None
    k2._m224_last_full_ts = time.time()
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODE", "offline_eval")
    # offline_eval 不会触发 load_model；仅验证批量累计
    nodes = [type("N", (), {"node_id": f"n{i}"})() for i in range(299)]
    k2._m224_shadow_pass([], nodes)
    assert k2._m224_new_samples == 299
    nodes2 = [type("N", (), {"node_id": f"m{i}"})() for i in range(200)]
    k2._m224_shadow_pass([], nodes2)
    assert k2._m224_new_samples == 499 and starts == []
