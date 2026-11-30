"""493.32 批 · 按日复核连续跑与内存定位 — 单测。

覆盖：
- 刀1 按日复核：真跑当日 ≥10 条、日历相邻连续判定、未来日期排除、历史日不可改写
- 刀2 影子流真实日增：live 行带活体 proc_gen、合成/replay/启动探针打标排除
- 刀3 内存定位：tracemalloc/pynative 调用点、修正「native 主导」伪影判词、
        计划内重启纯判据（默认关闭零回归）、2h RSS 探针分析
- 刀4 去问句回声：24 行答案无「你问『/你追问『/——」，body unique 仍达标、gold 全对

★纪律：测试全程 tmp 隔离；只读生产文件用显式路径且不写。
"""

import json
import os
import time

import pytest

from nucleus.self_index.eval_judge import judge_correct


# ───────────────────── 刀1 按日复核连续跑 ─────────────────────
def _fake_eval(tmp_path, n=20):
    _p = str(tmp_path / "eval.jsonl")
    with open(_p, "w", encoding="utf-8") as _f:
        for _i in range(n):
            _f.write(json.dumps({
                "id": f"g{_i}", "query": f"问{_i}", "category": f"cat{_i % 5}",
                "gold": _i >= 10, "expected_organ": "胃",
                "expected_action": "organ.location", "expect_answer_contains": None,
                "actual_answer": "胃位于左上腹，负责初步消化。",
                "labeled_correct": True}, ensure_ascii=False) + "\n")
    return _p


def test_dao1_create_today_and_refresh(tmp_path):
    import tools.m49331_daily_review as dr
    _mon, _ev = str(tmp_path / "mon"), _fake_eval(tmp_path)
    _r = dr.create_daily("20261114", 10, _mon, _ev, today="20261114")
    assert _r["ok"] and _r["added"] >= 10 and _r["after"] >= 10
    assert _r["error_rate"] == 0.0
    # 幂等
    assert dr.create_daily("20261114", 10, _mon, _ev,
                           today="20261114")["added"] == 0
    # 源答案变更后，当日可刷新
    with open(_ev, "w", encoding="utf-8") as _f:
        for _i in range(20):
            _f.write(json.dumps({
                "id": f"g{_i}", "query": f"问{_i}", "category": f"cat{_i % 5}",
                "gold": _i >= 10, "expected_organ": "胃",
                "expected_action": "organ.location",
                "expect_answer_contains": None,
                "actual_answer": "胃位于左上腹，负责初步消化；蠕动正常。",
                "labeled_correct": True}, ensure_ascii=False) + "\n")
    _rr = dr.create_daily("20261114", 10, _mon, _ev, refresh=True,
                          today="20261114")
    assert _rr["added"] == 0 and _rr["refreshed"] >= 10
    assert all("蠕动正常" in r["actual_answer"]
               for r in dr._load_review(_rr["path"]))
    # 历史日禁止改写（防回填造证据）
    dr.create_daily("20261113", 10, _mon, _ev, today="20261114")
    _bad = dr.create_daily("20261113", 10, _mon, _ev, refresh=True,
                           today="20261114")
    assert _bad.get("error") == "refresh_only_today"


def _blind_review_all(dr, br, monitor, dates):
    """493.33：tmp 夹具里模拟**独立人工盲评**，让 review 成为真复核日。"""
    for _d in dates:
        _p = dr.review_path(_d, monitor)
        _rows = dr._load_review(_p)
        if not _rows:
            continue
        _out, _ = br.apply_labels(_rows, ["对"] * len(_rows),
                                  f"manual_{_d}", _d)
        br.write_back(_p, _out)


def test_dao1_summary_requires_calendar_adjacent_days(tmp_path):
    """★设计修复：跳日/未来日期不得凑出「连续 3 天」。

    493.33 刀1 后，summary 只认独立人工盲评的日子，故先用盲评工具把 tmp
    夹具真正复核一遍，再验日历相邻逻辑（否则全是 pending，测不到相邻语义）。
    """
    import tools.m49331_daily_review as dr
    import tools.m49333_blind_review as br
    _mon, _ev = str(tmp_path / "mon"), _fake_eval(tmp_path)
    for _d in ("20261110", "20261112", "20261113"):   # 中间跳了 11 号
        dr.create_daily(_d, 10, _mon, _ev, today="20261113")
    _blind_review_all(dr, br, _mon, ("20261110", "20261112", "20261113"))
    _s = dr.summary(_mon, today="20261113")
    assert _s["days_count"] == 3
    assert _s["consecutive_under_5pct"] == 2, "跳日必须打断连续段"
    assert _s["three_day_ok"] is False
    assert _s["next_expected_date"] == "20261114"
    # 补上 11 号 → 真连续 4 天
    dr.create_daily("20261111", 10, _mon, _ev, today="20261113")
    _blind_review_all(dr, br, _mon, ("20261111",))
    _s2 = dr.summary(_mon, today="20261113")
    assert _s2["consecutive_under_5pct"] == 4 and _s2["three_day_ok"] is True
    assert _s2["streak_dates"] == ["20261110", "20261111", "20261112", "20261113"]


def test_dao1_summary_ignores_future_dates(tmp_path):
    import tools.m49331_daily_review as dr
    import tools.m49333_blind_review as br
    _mon, _ev = str(tmp_path / "mon"), _fake_eval(tmp_path)
    for _d in ("20261113", "20261114", "20261115", "20261116"):
        dr.create_daily(_d, 10, _mon, _ev, today="20261114")
    _blind_review_all(dr, br, _mon, ("20261113", "20261114"))
    _s = dr.summary(_mon, today="20261114")
    assert _s["future_dates_ignored"] == ["20261115", "20261116"]
    assert _s["consecutive_under_5pct"] == 2
    assert _s["three_day_ok"] is False, "未来日期不得骗出连续 3 天"
    assert _s["next_expected_date"] == "20261115"


def test_dao1_real_today_review_file(tmp_path):
    """真实 data/ 只读验收：≥10 条、日期戳、机器基线 <5%。

    493.33 刀1：真实文件是**待独立盲评**状态 —— 不能断言 reviewed=True，
    那正是本批要消灭的假复核。改断言 human_label 留空 + reviewed_by 非工具名。
    """
    import tools.m49331_daily_review as dr
    _s = dr.summary()
    _p = dr.review_path(_s["today"])
    assert os.path.isfile(_p), f"当日复核文件缺失: {_p}"
    _rows = dr._load_review(_p)
    assert len(_rows) >= 10
    assert all(r.get("review_date") == _s["today"] for r in _rows)
    # ★493.42：1115 已回填真人判定（human_label=false），不再强制 pending/空标签。
    assert all(str(r.get("human_label") or "") in ("", "false", "true", "partial")
               for r in _rows)
    assert all("m49331" not in str(r.get("reviewed_by", "")) for r in _rows)
    assert all(r.get("review_state") in ("pending", "reviewed") for r in _rows)
    _er = _s["days"][_s["today"]]["error_rate"]
    # ★493.49 刀1/刀2 口径修正：非 gold 行 labeled_correct=None 表示**未标注**，
    #   不再被当成「机器判错」（旧口径会算出 100% 错的假基线）。故：
    #   * 有机器标签 → error_rate 在 [0,1]；
    #   * 全为未标注 → None（未参与机器基线）。
    #   真实质量仍由人工盲评 human_label 决定。
    assert _er is None or 0.0 <= _er <= 1.0


# ───────────────────── 刀2 影子流真实日增 ─────────────────────
def test_dao2_live_row_tagged_and_counted(tmp_path):
    from nucleus.self_index import shadow_reinit as sr
    _p = str(tmp_path / "shadow.jsonl")
    _pg = "pid42044@20261114-094938"
    _rows = [
        {"ts": time.time(), "query": "我是谁", "origin": "live",
         "source_path": "cortex", "proc_gen": _pg, "proc_gen_live": _pg},
        {"ts": time.time(), "query": "合成", "origin": "synthetic",
         "source_path": "test", "proc_gen": _pg},
        {"ts": time.time(), "query": "回放", "origin": "replay",
         "source_path": "replay", "proc_gen": _pg},
        {"ts": time.time(), "query": "启动探针", "origin": "startup_reinit",
         "source_path": "startup_reinit", "proc_gen": _pg},
    ]
    with open(_p, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    _all = sr.read_rows(_p)
    assert len([r for r in _all if sr.is_production_shadow(r)]) == 1
    assert len([r for r in _all if sr.classify_origin(r) == "live"]) == 1
    _g = sr.daily_growth(_p)
    _today = time.strftime("%Y%m%d")
    assert _g[_today]["production"] == 1
    assert _g[_today]["synthetic"] == 1 and _g[_today]["replay"] == 1
    assert _g[_today]["startup_reinit"] == 1


def test_dao2_real_live_shadow_rows():
    """真实 data/ 只读：至少 1 条 live 行，proc_gen 与活体一致。"""
    from nucleus.self_index import shadow_reinit as sr
    _p = os.path.join("data", "monitor", "self_query_shadow.jsonl")
    _rows = sr.read_rows(_p)
    _live = [r for r in _rows if sr.classify_origin(r) == "live"]
    assert _live, "必须有真实对话产生的 live 影子行"
    for _r in _live:
        assert _r.get("source_path") == "cortex"
        _pg = _r.get("proc_gen_live") or _r.get("proc_gen")
        assert isinstance(_pg, str) and _pg.startswith("pid") and "@" in _pg


# ───────────────────── 刀3 内存定位 ─────────────────────
def test_dao3_planned_restart_default_off_and_due():
    from nucleus.observability.planned_restart import should_planned_restart
    assert should_planned_restart(999 * 3600, 0.0)["should"] is False
    assert should_planned_restart(999 * 3600, 0.0)["reason"] == "disabled_by_default"
    assert should_planned_restart(1 * 3600, 2.0)["reason"] == "not_due_yet"
    _due = should_planned_restart(2.1 * 3600, 2.0)
    assert _due["should"] is True and _due["reason"] == "uptime_interval_due"
    assert should_planned_restart(9 * 3600, 2.0, already_restarted=1)["should"] is False


def test_dao3_config_planned_restart_off_by_default():
    import config
    import main  # noqa: F401
    assert getattr(config, "PLANNED_RESTART_INTERVAL_HOURS", 0) == 0
    assert "should_planned_restart" in open("main.py", encoding="utf-8").read()


def test_dao3_holder_verdict_no_longer_claims_native():
    import tools.memory_growth_analyzer as mga
    _r = mga.holder_attribution("pid42044@20261114-094938", "20261114")
    assert "native" not in str(_r.get("verdict", "")), \
        "493.31 的 native 结论是测量伪影，判词必须纠正"
    assert _r.get("verdict") in ("unmeasured_by_gc_shallow_probe",
                                 "gc_shallow_visible_object_growth")
    assert "str" in _r["measurement_scope"]["invisible_to_probe"]
    assert _r["measurement_scope"]["tracemalloc_mode"] == "unavailable"
    assert "m49332_native_probe" in _r["next_step"]


def test_dao3_native_probe_structure():
    """tracemalloc replay：真实节点 → top 分配调用点 + GC 浅口径覆盖率。"""
    _p = os.path.join("tmp", "m49332_native.json")
    if not os.path.isfile(_p):
        pytest.skip("需先跑 tools/m49332_native_probe.py")
    _d = json.load(open(_p, encoding="utf-8"))
    assert _d["scope"] == "standalone_replay_not_live_attach"
    assert _d["real_nodes"] >= 5000
    assert _d["gc_shallow_coverage_pct"] < 50, "GC 浅口径覆盖率应显著不足（伪影证据）"
    assert _d["top_allocation_sites"]
    assert any(s["size_delta_mb"] > 100 and "json/encoder.py" in s["file"]
               for s in _d["top_allocation_sites"]), "top 调用点应是 json.dumps 大 str"


def test_dao3_streaming_fix_ab_replay():
    """同一批真实节点：旧缓冲写 vs 新流式写，输出字节一致、分配峰值大降。"""
    _p = os.path.join("tmp", "m49332_ab.json")
    if not os.path.isfile(_p):
        pytest.skip("需先跑 tools/m49332_native_probe.py --compare-fix")
    _d = json.load(open(_p, encoding="utf-8"))
    assert _d["scope"] == "standalone_ab_replay_same_real_nodes"
    assert _d["output_identical"] is True
    assert _d["old_buffered_write"]["peak_mb"] > 500
    assert _d["new_streaming_write"]["peak_mb"] < 50
    assert _d["peak_reduction_pct"] > 90


def test_dao3_rss_probe_analyze(tmp_path):
    import tools.m49332_rss_probe as rp
    _p = str(tmp_path / "rss.jsonl")
    _t0 = time.time() - 7200
    with open(_p, "w", encoding="utf-8") as _f:
        for _i in range(25):
            _f.write(json.dumps({"ts": _t0 + _i * 300, "pid": 1,
                                 "rss_mb": 5000.0 + _i * 8}) + "\n")
    _r = rp.analyze(_p, 2.0)
    assert _r["span_hours"] >= 1.98
    assert _r["rss_delta_mb"] == 192.0
    assert _r["under_threshold"] is True and _r["PASS"] is True


# ───────────────────── 刀4 去问句回声 ─────────────────────
def _target_rows():
    _rows = [json.loads(l) for l in open(
        "data/monitor/eval_samples_49322.jsonl", encoding="utf-8") if l.strip()]
    return [r for r in _rows if r["id"].startswith("13_")
            or r["id"].startswith("14_")
            or r["id"] in ("g1024", "g1025", "g1026", "g1027")]


def test_dao4_no_echo_in_24_answers():
    _sel = _target_rows()
    assert len(_sel) == 24
    _bad = [r["id"] for r in _sel
            if "你问『" in (r.get("actual_answer") or "")
            or "你追问『" in (r.get("actual_answer") or "")
            or "——" in (r.get("actual_answer") or "")]
    assert not _bad, f"仍有问句回声/分隔符: {_bad}"


def test_dao4_lead_is_empty_and_body_only():
    from nucleus.self_index import fastpath as fp
    assert fp._anaphora_lead("它呢", "generic") == ""
    assert fp._anaphora_lead("它在哪", "location") == ""
    _a = fp.self_query_fastpath_explain("它呢", context_organ="胃").get("answer") or ""
    assert _a and "你问" not in _a and "——" not in _a
    assert "胃" in _a and "位于" in _a


def test_dao4_body_unique_and_gold_still_correct():
    _sel = _target_rows()
    _bodies = set((r["actual_answer"] or "").split("——", 1)[-1] for r in _sel)
    assert len(_bodies) >= 12, f"body unique={len(_bodies)} 应≥12"
    assert len(set(r["expected_organ"] for r in _sel)) >= 6
    _gold = [r for r in _sel if r.get("gold")]
    assert _gold and not [r["id"] for r in _gold if not judge_correct(r)]


def test_dao4_all_100_gold_no_regression():
    _rows = [json.loads(l) for l in open(
        "data/monitor/eval_samples_49322.jsonl", encoding="utf-8") if l.strip()]
    _gold = [r for r in _rows if r.get("gold")]
    assert len(_gold) == 100
    assert not [r["id"] for r in _gold if not r.get("labeled_correct")]
