"""493.49 批 · 盲评工具修复 + fastpath 灰度接线 —— 回归测试。

覆盖刀1（partial 0.5 错）、刀2（复核行 answer_class/answer_source）、
刀3（--day 一天 10 条）、刀4（_gray_hit 命中率/稳定性）、刀5（灰度指标结构）。

刀3 依赖 `data/monitor/eval_blind_preset_49348.jsonl`（gitignored，缺失则 skip）。
"""
import json
import os

import pytest

from nucleus.self_index.fastpath import fastpath_gray_hit
from tools.m49331_daily_review import build_review_rows, summary
from tools.m49333_blind_review import apply_labels

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PRESET = os.path.join(_ROOT, "data", "monitor", "eval_blind_preset_49348.jsonl")


def _blank_rows(n=10):
    return [{"id": f"x{i}", "human_label": "", "machine_labeled_correct": False}
            for i in range(n)]


# ── 刀1：partial 按 0.5 错计入（防「全填部分」稀释） ──

def test_m49349_knife1_all_partial_is_half_error():
    _out, _res = apply_labels(_blank_rows(10), ["部分"] * 10, "xiaolin", "20261116")
    assert _out is not None, _res
    assert _res["human_error_rate"] == 0.5
    assert _res["partial_count"] == 10
    assert _res["degrade_rate"] == 1.0


def test_m49349_knife1_mixed_false_partial():
    _out, _res = apply_labels(_blank_rows(10), ["错"] * 5 + ["部分"] * 5,
                              "xiaolin", "20261116")
    assert _out is not None, _res
    assert _res["human_error_rate"] == 0.75
    assert _res["partial_count"] == 5
    assert _res["degrade_rate"] == 0.5


def test_m49349_knife1_all_true_is_zero_error():
    _out, _res = apply_labels(_blank_rows(10), ["对"] * 10, "xiaolin", "20261116")
    assert _out is not None, _res
    assert _res["human_error_rate"] == 0.0
    assert _res["partial_count"] == 0


def test_m49349_knife1_summary_partial_not_zero(tmp_path):
    """summary 同口径：全填 partial → human_error_rate=0.5、three_day_ok=False。"""
    _p = tmp_path / "eval_review_20261115.jsonl"
    with open(_p, "w", encoding="utf-8") as _f:
        for _i in range(10):
            _f.write(json.dumps({
                "id": f"z{_i}", "human_label": "partial",
                "reviewed_by": "xiaolin", "review_date": "20261115",
                "machine_labeled_correct": False,
            }, ensure_ascii=False) + "\n")
    _s = summary(str(tmp_path), "20261116")
    _d = _s["days"]["20261115"]
    assert _d["human_error_rate"] == 0.5
    assert _d["partial_count"] == 10
    assert _d["degrade_rate"] == 1.0
    assert _s["three_day_ok"] is False


# ── 刀2：复核行固化 answer_class + answer_source ──

def test_m49349_knife2_review_rows_have_answer_class():
    _src = [
        {"id": "a1", "query": "q1", "category": "03_器官状态", "gold": False,
         "actual_answer": "心脏 的运行状态：当前系统器官状态：器官数 56、运行 67；无锁等待记录。"},
        {"id": "a2", "query": "q2", "category": "07_模块效果", "gold": False,
         "actual_answer": "本地只沉淀模块图的结构调用关系，没有「禁用/移除/缺失后」的"
                          "效果与副作用数据，不能推断反事实后果。"},
        {"id": "a3", "query": "q3", "category": "10_代码指称", "gold": False,
         "actual_answer": "SelfIndexStore 在代码路径 nucleus/self_index/store.py。"},
    ]
    _rows = build_review_rows(_src, "20261116", min_rows=3)
    _by = {str(r["id"]): r for r in _rows}
    assert _by["a1"]["answer_class"] == "substantive"
    assert _by["a2"]["answer_class"] == "out_of_scope"
    assert _by["a3"]["answer_class"] == "code_path_expected"
    for _r in _rows:
        assert "answer_source" in _r


def test_m49349_knife2_machine_none_not_counted_as_wrong(tmp_path):
    """machine_labeled_correct=None（统一抽样行）不得被当成机器判错。"""
    _p = tmp_path / "eval_review_20261115.jsonl"
    with open(_p, "w", encoding="utf-8") as _f:
        for _i in range(10):
            _f.write(json.dumps({
                "id": f"n{_i}", "machine_labeled_correct": None,
                "human_label": "", "reviewed_by": "blind_review",
                "review_date": "20261115",
            }, ensure_ascii=False) + "\n")
    _s = summary(str(tmp_path), "20261116")
    _d = _s["days"]["20261115"]
    assert _d["wrong"] == 0
    assert _d["error_rate"] is None


def test_m49349_knife2_answer_source_from_source_row():
    _src = [{"id": "b1", "query": "q", "category": "03_器官状态", "gold": False,
             "actual_answer": "心脏 的运行状态：无锁等待记录。",
             "answer_source": "local"}]
    _rows = build_review_rows(_src, "20261116", min_rows=1)
    assert _rows[0]["answer_source"] == "local"


# ── 刀3：--day 抽当天 10 条（统一工作流） ──

def test_m49349_knife3_day_review_10_rows(tmp_path):
    if not os.path.isfile(_PRESET):
        pytest.skip("30 条盲评样本缺失（data gitignored，先跑 --build）")
    from tools.m49348_blind_preset import build_day_review
    _res = build_day_review("20261116", per_day=10, monitor=str(tmp_path))
    assert not _res.get("error"), _res
    assert _res["day_rows"] == 10
    _rows = [json.loads(l) for l in open(_res["path"], encoding="utf-8") if l.strip()]
    assert len(_rows) >= 10
    assert all(str(r.get("review_date")) == "20261116" for r in _rows)
    assert all("answer_class" in r for r in _rows)
    assert all(str(r.get("human_label") or "") == "" for r in _rows), "不得预填人工标签"
    assert all(str(r.get("answer_source") or "") != "none" for r in _rows)


def test_m49349_knife3_day_review_keeps_human_labels(tmp_path):
    if not os.path.isfile(_PRESET):
        pytest.skip("30 条盲评样本缺失（data gitignored）")
    from tools.m49348_blind_preset import build_day_review
    _res1 = build_day_review("20261116", per_day=10, monitor=str(tmp_path))
    assert not _res1.get("error"), _res1
    # 模拟小林已把第 1 条标成 false
    _rows = [json.loads(l) for l in open(_res1["path"], encoding="utf-8") if l.strip()]
    _rid = _rows[0]["id"]
    _rows[0].update({"human_label": "false", "reviewed": True,
                     "reviewed_by": "xiaolin", "review_state": "done"})
    with open(_res1["path"], "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    _res2 = build_day_review("20261116", per_day=10, monitor=str(tmp_path))
    assert not _res2.get("error"), _res2
    _again = [json.loads(l) for l in open(_res2["path"], encoding="utf-8") if l.strip()]
    _kept = [r for r in _again if str(r.get("id")) == _rid][0]
    assert _kept["human_label"] == "false"
    assert _kept["reviewed_by"] == "xiaolin"


# ── 刀4：_gray_hit 边界 / 稳定性 / 命中率 ──

def test_m49349_knife4_gray_boundaries():
    assert fastpath_gray_hit("s", "q", 0) is False
    assert fastpath_gray_hit("s", "q", -5) is False
    assert fastpath_gray_hit("s", "q", 100) is True
    assert fastpath_gray_hit("s", "q", 150) is True


def test_m49349_knife4_gray_stable_same_session_query():
    _vals = {fastpath_gray_hit("sess-A", "同一个问题", 50) for _ in range(50)}
    assert len(_vals) == 1, "同 session 同 query 必须稳定命中"


def test_m49349_knife4_gray_rate_about_1pct():
    # n=1000, p=1% → 均值 10、σ≈3.15；取 4–18（约 ±2.5σ）既验「≈1%」又不因抽样波动误报
    _hits = sum(1 for i in range(1000) if fastpath_gray_hit(f"s{i}", f"问题{i}", 1))
    assert 4 <= _hits <= 18, f"pct=1 命中 {_hits}/1000 偏离 1% 太远"


def test_m49349_knife4_gray_normalizes_whitespace_and_case():
    assert (fastpath_gray_hit("s", "ABC  DEF", 37)
            == fastpath_gray_hit("s", "  abc def  ", 37))


# ── 刀5：灰度指标结构 + 未上线不误报回滚 ──

def test_m49349_knife5_gray_metrics_shape():
    from tools.m49341_observation_monitor import _m49349_gray_metrics
    _d = _m49349_gray_metrics()
    for _k in ("gray_percent", "shadow_rows", "gray_rows", "gray_hit_rate",
               "gray_review_rows", "gray_error_rate", "graceful_rate",
               "latency_p95_ms", "gray_error_rows", "error_rate",
               "rollback_reasons", "rolled_back"):
        assert _k in _d, f"灰度指标缺 {_k}"
    assert isinstance(_d["rollback_reasons"], list)
