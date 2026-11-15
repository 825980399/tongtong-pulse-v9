"""493.31 批 · 影子流恢复 / 测试隔离 / 按日复核 / 内存实测 — 单测。

全部 tmp_path 隔离（刀2）：本文件零写生产 data/。真实 data/ 上的两轮重启验收
由 ``tools/m49331_verify_restart.py``（运维脚本，非 pytest）承担。
"""

import json
import os

import pytest

from nucleus.mnemosyne import ledger_selfheal as ls
from nucleus.self_index import fastpath as fp
from nucleus.self_index import shadow_reinit as sr


# ───────────────── 刀0 两套账启动自愈 ─────────────────
def _seed_ledgers(root, applied=3, wipe_applied=True):
    """造三本账（真实结构），主账 applied 条目被抹掉 = 重启前实测状态。"""
    import time
    _si = os.path.join(root, "self_index")
    os.makedirs(_si, exist_ok=True)
    _at = []
    _chains = {}
    for _i in range(applied):
        _rid = f"semantic_lesson:rule{_i}"
        _vid = f"vl_old_{_i}"
        _at.append({"rule_id": _rid, "result": "applied",
                    "verification_learning_id": _vid})
        _chains[_rid] = {"vl_id": _vid, "applied": True,
                         "recovered_at": time.time()}
    with open(os.path.join(_si, "absorb_trace.jsonl"), "w", encoding="utf-8") as _f:
        for _r in _at:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    with open(os.path.join(_si, "ledger_recovery_links.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"chains": _chains}, _f, ensure_ascii=False)
    _entries = [{"id": f"vl_base_{_i}", "applied": False,
                 "remediation_triggered": False} for _i in range(5)]
    if not wipe_applied:
        _entries += [{"id": _vid, "applied": True} for _vid in
                     (_chains[k]["vl_id"] for k in _chains)]
    with open(os.path.join(root, "verification_learning.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"version": "v1.0", "updated_at": time.time(),
                   "entries": _entries}, _f, ensure_ascii=False)


def test_dao0_diagnose_detects_dangling(tmp_path):
    _seed_ledgers(str(tmp_path))
    _d = ls.diagnose(str(tmp_path))
    assert _d["main_applied"] == 0
    assert len(_d["dangling"]) == 3
    assert not _d["healthy"]


def test_dao0_selfheal_two_restarts(tmp_path):
    """两轮冷启动（每轮新建 hub = 重启语义）：applied≥1 且 vl_id 全部可解析。"""
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    _root = str(tmp_path)
    _seed_ledgers(_root)
    _r1 = ls.selfheal_on_startup(
        hub=VerificationLearningHub(
            file_path=os.path.join(_root, "verification_learning.json")),
        root=_root)
    assert _r1["status"] == "replayed"
    assert len(_r1["replayed"]) == 3
    assert _r1["after"]["healthy"]
    _r2 = ls.selfheal_on_startup(
        hub=VerificationLearningHub(
            file_path=os.path.join(_root, "verification_learning.json")),
        root=_root)
    assert _r2["status"] == "healthy"
    assert _r2["replayed"] == [], "第二轮必须幂等、零重放"
    assert _r2["after"]["main_applied"] >= 1
    # 锚点逐字：sidecar 每条链 vl_id 在主账可解析
    _entries = json.load(open(os.path.join(_root, "verification_learning.json"),
                              encoding="utf-8"))["entries"]
    _main = {e.get("id") for e in _entries}
    _chains = json.load(open(
        os.path.join(_root, "self_index", "ledger_recovery_links.json"),
        encoding="utf-8"))["chains"]
    for _rid, _c in _chains.items():
        assert _c["vl_id"] in _main, f"{_rid} vl_id 悬空"
    assert sum(1 for e in _entries if e.get("applied")) >= 1


def test_dao0_selfheal_no_applied_trace_is_noop(tmp_path):
    _root = str(tmp_path)
    os.makedirs(os.path.join(_root, "self_index"), exist_ok=True)
    with open(os.path.join(_root, "self_index", "absorb_trace.jsonl"), "w",
              encoding="utf-8") as _f:
        _f.write(json.dumps({"rule_id": "x", "result": "skipped"}) + "\n")
    _r = ls.selfheal_on_startup(hub=object(), root=_root)
    assert _r["status"] == "no_applied_trace"


def test_dao0_main_start_wires_startup_selfheal():
    _src = open("main.py", encoding="utf-8").read()
    assert "selfheal_on_startup()" in _src, "main.start 须非阻断调用启动自愈"
    assert "两套账启动自愈" in _src


# ───────────────── 刀1 影子流恢复 ─────────────────
def test_dao1_startup_reinit_writes_tagged_row(tmp_path):
    _p = str(tmp_path / "shadow.jsonl")
    _r = sr.reinit_on_startup(path=_p)
    assert _r["wrote"] is True
    assert _r["rows_after"] == _r["rows_before"] + 1
    assert _r["origin"] == "startup_reinit"
    assert _r["proc_gen"] and "@" in str(_r["proc_gen"])
    _row = sr.read_rows(_p)[-1]
    assert _row["source_path"] == "startup_reinit"
    assert not sr.is_production_shadow(_row), "启动探针不得计入生产影子"


def test_dao1_live_row_has_live_proc_gen(tmp_path, monkeypatch):
    _p = str(tmp_path / "shadow.jsonl")
    monkeypatch.setattr(fp, "_SHADOW_PATH_OVERRIDE", _p, raising=False)
    fp.record_self_query_shadow("胃在哪", {"answer": "胃在左上腹",
                                          "organ": "胃", "confidence": 0.9},
                                source_path="cortex")
    _row = sr.read_rows(_p)[-1]
    assert sr.is_production_shadow(_row)
    assert _row["proc_gen"] == fp.live_proc_gen()
    assert _row["proc_gen_live"] == _row["proc_gen"]
    assert "pid" in str(_row["proc_gen"])


def test_dao1_synthetic_and_replay_excluded(tmp_path, monkeypatch):
    _p = str(tmp_path / "shadow.jsonl")
    monkeypatch.setattr(fp, "_SHADOW_PATH_OVERRIDE", _p, raising=False)
    fp.record_self_query_shadow("合成Q", {"answer": "a"},
                                source_path="cortex", origin="synthetic")
    fp.record_self_query_shadow("演练Q", {"answer": "a"},
                                source_path="cortex", origin="replay")
    _rows = sr.read_rows(_p)
    assert len(_rows) == 2
    assert all(not sr.is_production_shadow(r) for r in _rows)
    _g = sr.daily_growth(_p)
    _day = list(_g.values())[0]
    assert _day["production"] == 0
    assert _day["synthetic"] == 1 and _day["replay"] == 1


def test_dao1_legacy_replay_rows_excluded(tmp_path):
    """历史无 origin 的 replay_*/sess_m49324_* 演练行也不计入生产。"""
    _p = str(tmp_path / "shadow.jsonl")
    with open(_p, "w", encoding="utf-8") as _f:
        for _sid in ("replay_5", "sess_m49324_A", "offline_local:123"):
            _f.write(json.dumps({"ts": 1794562219.565, "session_id": _sid,
                                 "source_path": "offline_local"}) + "\n")
    assert sr.classify_origin({"session_id": "replay_5"}) == "replay"
    assert sr.classify_origin({"session_id": "sess_m49324_A"}) == "synthetic"
    assert sr.classify_origin({"source_path": "cortex"}) == "live_legacy"
    assert sr.is_production_shadow({"source_path": "cortex"})


def test_dao1_daily_growth_counts_live_only(tmp_path, monkeypatch):
    _p = str(tmp_path / "shadow.jsonl")
    monkeypatch.setattr(fp, "_SHADOW_PATH_OVERRIDE", _p, raising=False)
    for _i in range(3):
        fp.record_self_query_shadow(f"真实对话{_i}", {"answer": "a"},
                                    source_path="cortex")
    sr.reinit_on_startup(path=_p)
    _g = sr.daily_growth(_p)
    _day = list(_g.values())[0]
    assert _day["production"] == 3
    assert _day["startup_reinit"] == 1
    assert _day["total"] == 4
    assert _day["proc_gens"]


def test_dao1_grow_shadow_tool_tags_synthetic():
    _src = open("tools/m49324_grow_shadow.py", encoding="utf-8").read()
    assert 'origin="synthetic"' in _src


def test_dao1_main_start_wires_shadow_reinit():
    _src = open("main.py", encoding="utf-8").read()
    assert "reinit_on_startup()" in _src
    assert "影子流启动恢复" in _src


# ───────────────── 刀2 测试隔离 ─────────────────
def test_dao2_conftest_isolation_unconditional():
    """隔离 fixture 不得被 is_framework_running() 门控（活体在跑也必须生效）。"""
    _src = open("tests/conftest.py", encoding="utf-8").read()
    assert "def m49331_isolate_production_writes" in _src
    _body = _src.split("def m49331_isolate_production_writes")[1].split(
        "@pytest.fixture")[0]
    assert "is_framework_running" not in _body, "隔离不得被框架运行态门控"


def test_dao2_default_roots_are_injectable():
    from nucleus.self_index import store as _st
    from nucleus.mnemosyne import verification_learning_hub as _vh
    assert _st.DEFAULT_ROOT == "data/self_index"
    assert _vh.DEFAULT_FILE_PATH == "data/verification_learning.json"
    assert callable(fp.shadow_path)


def test_dao2_selfindex_writes_to_explicit_tmp(tmp_path):
    _st = pytest.importorskip("nucleus.self_index.store")
    _s = _st.SelfIndexStore(root=str(tmp_path / "si"))
    _s._dump("unit_probe", {"ok": True})
    assert (tmp_path / "si" / "unit_probe.json").is_file()
    assert not os.path.isfile(os.path.join("data", "self_index",
                                           "unit_probe.json"))


# ───────────────── 刀3 按日复核 ─────────────────
def test_dao3_daily_review_creates_dated_file(tmp_path):
    import tools.m49331_daily_review as dr
    _eval = str(tmp_path / "eval.jsonl")
    with open(_eval, "w", encoding="utf-8") as _f:
        # ★493.37 刀2：抽样池已是「非 gold 优先」（493.34 刀1），测试数据须含非 gold，
        #   否则全 gold 池抽不出复核行（旧数据在全 gold 时代成立，非本批 bug）。
        for _i in range(20):
            _f.write(json.dumps({
                "id": f"n{_i}", "query": f"问{_i}",
                "category": f"cat{_i % 5}", "gold": _i >= 10,
                "expected_organ": "胃", "expected_action": "organ.location",
                "expect_answer_contains": None, "actual_answer": "胃在左上腹",
                "labeled_correct": True}, ensure_ascii=False) + "\n")
    _r = dr.create_daily("20261113", 10, str(tmp_path), _eval)
    assert _r["ok"] and _r["added"] >= 10 and _r["after"] >= 10
    assert _r["error_rate"] == 0.0
    assert os.path.basename(_r["path"]) == "eval_review_20261113.jsonl"
    _rows = dr._load_review(_r["path"])
    # ★493.37 刀2：非 gold 占主体（≥7/10），且不抽 01/02 类 gold 污染
    assert sum(1 for r in _rows if not r.get("gold")) >= 7, "非 gold 应占主体"
    assert all(str(r.get("category") or "") not in ("01_器官位置", "02_器官别名")
               or not r.get("gold") for r in _rows), "不应抽到 01/02 类 gold 污染"
    assert all(r["review_date"] == "20261113" for r in _rows)
    # 493.33 刀1：抽样脚本只留空，不得自动填人工标签 / 不得自报已复核。
    assert all(r["human_label"] == "" for r in _rows)
    assert all(r["reviewed"] is False for r in _rows)
    assert all("m49331" not in str(r.get("reviewed_by", "")) for r in _rows)
    assert len({str(r["id"]) for r in _rows}) >= 10
    # 幂等：再跑一次零新增
    _r2 = dr.create_daily("20261113", 10, str(tmp_path), _eval)
    assert _r2["added"] == 0 and _r2["after"] == _r["after"]


def test_dao3_summary_requires_real_consecutive_days(tmp_path):
    import tools.m49331_daily_review as dr
    _s = dr.summary(str(tmp_path))
    assert _s["days_count"] == 0
    assert _s["three_day_ok"] is False, "不得伪造连续 3 天"


# ───────────────── 刀4 内存实测 CLI ─────────────────
def test_dao4_snapshot_compare_cli_exists():
    import tools.memory_growth_analyzer as m
    assert callable(m.make_snapshot) and callable(m.compare_files)
    assert callable(m.telemetry_windows) and callable(m.live_rss_mb)


def test_dao4_compare_files_delta(tmp_path):
    import time
    import tools.memory_growth_analyzer as m
    _a, _b = str(tmp_path / "a.json"), str(tmp_path / "b.json")
    with open(_a, "w", encoding="utf-8") as _f:
        _f.write(json.dumps({"ts": 1000.0, "rss_mb": 5000.0,
                             "top_object_types": [{"type": "dict", "count": 10}]}) + "\n")
    with open(_b, "w", encoding="utf-8") as _f:
        _f.write(json.dumps({"ts": 1000.0 + 7200, "rss_mb": 5300.0,
                             "top_object_types": [{"type": "dict", "count": 12}]}) + "\n")
    _r = m.compare_files(_a, _b)
    assert _r["rss_delta_mb"] == 300.0
    assert _r["span_hours"] == 2.0 and _r["span_ge_2h"] is True
    assert _r["under_500mb"] is True
    assert _r["delta_top_types"][0]["delta"] == 2


def test_dao4_telemetry_window_real_windows():
    """真实 22h 时序应能给出 2h 窗口（不依赖等墙钟 2 小时）。"""
    import tools.memory_growth_analyzer as m
    _p = os.path.join("data", "monitor", "memory_by_organ_20261113.json")
    if not os.path.isfile(_p):
        pytest.skip("活体 RSS 时序未生成")
    _r = m.telemetry_windows(_p, 2.0)
    assert "error" not in _r
    assert _r["samples"] >= 100 and _r["windows"] >= 1
    assert _r["total_span_hours"] >= 20
    assert "latest_window" in _r and "worst_window" in _r
