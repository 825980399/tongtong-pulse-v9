"""493.59 批 · gate4 分母修复 + gate5 当前基准判定 —— 回归测试。"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49353_cutover_gate as gate  # noqa: E402
from tools import m49359_gate5_bench as bench  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


# ── 刀1：gate4 分母 = replay 全集 ──

def _gate4_env(tmp_path, monkeypatch, true_err: int, rows: int = 150):
    import config
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(config, "M49345_FASTPATH_GRAY_PERCENT", 100)
    _split = os.path.join(str(tmp_path), "m49357_replay_17_split.jsonl")
    _items = []
    for _i in range(17):
        _items.append({"human_label": "真错" if _i < true_err else "合理拒答",
                       "reviewed_by": "星轨"})
    _write_jsonl(_split, _items)
    with open(os.path.join(str(tmp_path), "m49357_replay_quality.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"passed": True, "split_path": _split, "rows": rows,
                   "true_error_rate_pct": 1.33}, _f)


def test_m49359_knife1_denominator_is_full_set(tmp_path, monkeypatch):
    """7/150 = 4.67% 应 PASS（旧口径 7/17=41.18% 永不过）。"""
    _gate4_env(tmp_path, monkeypatch, true_err=7)
    _ok, _detail = gate._gate4()
    assert _ok is True, _detail
    assert "7/150" in _detail and "4.67%" in _detail
    assert "41.18" not in _detail


def test_m49359_knife1_over_line_fail(tmp_path, monkeypatch):
    """8/150 = 5.33% ≥5% → 应 FAIL。"""
    _gate4_env(tmp_path, monkeypatch, true_err=8)
    _ok, _detail = gate._gate4()
    assert _ok is False, _detail
    assert "5.33%" in _detail


# ── 刀2：current bench 判定 ──

def _bench_env(tmp_path, monkeypatch, live_p95: int, replay_ms: list[float]):
    _now = time.time()
    _rows = [{"ts": _now, "origin": "live", "source_path": "cortex",
              "elapsed_ms": live_p95, "query": f"q{i}"} for i in range(10)]
    _write_jsonl(str(tmp_path / "self_query_shadow.jsonl"), _rows)
    monkeypatch.setattr(bench, "_SHADOW", str(tmp_path / "self_query_shadow.jsonl"))
    # 用真正的 self_query_fastpath_explain 会产生不确定耗时，这里改走 predicate
    monkeypatch.setattr(bench, "_p", lambda v, q: (max(v) if v else None))
    return _rows


def test_m49359_knife2_verdict_historic_tail(tmp_path, monkeypatch):
    """历史 291ms、当前重放 ~46ms vs 离线 44.4ms → historic_tail。"""
    _rows = _bench_env(tmp_path, monkeypatch, live_p95=291, replay_ms=[46.0] * 10)
    # 直接构造 bench 输入：monkeypatch explain 为固定耗时
    import nucleus.self_index.fastpath as fp
    monkeypatch.setattr(fp, "self_query_fastpath_explain",
                        lambda q: {"answer": "x", "elapsed_ms": 46.0})
    _r = bench.bench(offline_ref=44.4)
    assert _r["strict_live_rows"] == len(_rows)
    assert _r["historical_live_p95_ms"] == 291
    assert _r["verdict"] == "historic_tail", _r
    assert _r["ratio_now_vs_offline"] is not None
    assert _r["ratio_now_vs_offline"] <= 2.0


def test_m49359_knife2_verdict_still_slow(tmp_path, monkeypatch):
    _bench_env(tmp_path, monkeypatch, live_p95=291, replay_ms=[300.0] * 10)
    import nucleus.self_index.fastpath as fp
    monkeypatch.setattr(fp, "self_query_fastpath_explain",
                        lambda q: {"answer": "x", "elapsed_ms": 300.0})
    _r = bench.bench(offline_ref=44.4)
    assert _r["verdict"] == "still_slow", _r


def test_m49359_knife2_today_rows_counted(tmp_path, monkeypatch):
    """today_live_rows 必须只算今天 ts（不把历史算成当前）。"""
    _now = time.time()
    _old = _now - 3 * 86400
    _rows = [{"ts": _now, "origin": "live", "source_path": "cortex",
              "elapsed_ms": 40, "query": "今天"},
             {"ts": _old, "origin": "live", "source_path": "cortex",
              "elapsed_ms": 400, "query": "三天前"}]
    _write_jsonl(str(tmp_path / "self_query_shadow.jsonl"), _rows)
    monkeypatch.setattr(bench, "_SHADOW", str(tmp_path / "self_query_shadow.jsonl"))
    import nucleus.self_index.fastpath as fp
    monkeypatch.setattr(fp, "self_query_fastpath_explain",
                        lambda q: {"answer": "x", "elapsed_ms": 40.0})
    _r = bench.bench(offline_ref=44.4)
    assert _r["today_live_rows"] == 1, _r
    assert _r["strict_live_rows"] == 2
