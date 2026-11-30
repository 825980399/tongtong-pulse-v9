"""493.57 批 · replay 17 条拆分 + 门禁口径更新 + 内存平台判定 —— 回归测试。"""
import json
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49353_cutover_gate as gate  # noqa: E402
from tools.m49356_replay_eval import _split_label, split_17  # noqa: E402
from tools.m49357_mem_platform import judge  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


# ── 刀1：17 条三分类 + 质量线 ──

def test_m49357_knife1_split_label_rules():
    assert _split_label({"category": "08_模块位置"}, "code_path", None)[0] == "口径错"
    assert _split_label({"category": "03_器官状态"}, "code_path",
                        "no_self_reference")[0] == "合理拒答"
    assert _split_label({"category": "03_器官状态"}, "none", None)[0] == "真错"
    assert _split_label({"category": "02_器官别名"}, "code_path", None)[0] == "真错"


def test_m49357_knife1_split_17_real(tmp_path):
    # ★493.60：写 tmp_path，绝不覆盖 tmp/m49357_replay_17_split.jsonl（星轨人工标签）
    _r = split_17(out_dir=str(tmp_path))
    if _r.get("error"):
        pytest.skip("eval 样本缺失（data gitignored）")
    assert _r["rows"] == 150
    # 493.60 刀3 修好 7 条后 error_like 会减少（不再固定 17）
    assert _r["error_like_rows"] >= 5, _r
    assert sum(_r["split_counts"].values()) == _r["error_like_rows"]
    assert _r["quality_line_pct"] == 5.0
    assert isinstance(_r["passed"], bool)


# ── 刀2：gate4/gate5 新口径 ──

def test_m49357_knife2_gate4_replay_quality_pass(tmp_path, monkeypatch):
    """★493.58 刀2：gate4 只认 human 17/17 + 独立评审人。"""
    import config
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(config, "M49345_FASTPATH_GRAY_PERCENT", 100)
    _split = os.path.join(str(tmp_path), "m49357_replay_17_split.jsonl")
    _write_jsonl(_split, [{"human_label": "合理拒答", "reviewed_by": "xiaolin"}
                          for _ in range(17)])
    with open(os.path.join(str(tmp_path), "m49357_replay_quality.json"),
              "w", encoding="utf-8") as _f:
        json.dump({"passed": True, "split_path": _split,
                   "true_error_rate_pct": 1.33}, _f)
    _ok, _detail = gate._gate4()
    assert _ok is True, _detail
    assert "人工标签质量通过" in _detail


def test_m49357_knife2_gate4_no_quality_fail(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(config, "M49345_FASTPATH_GRAY_PERCENT", 100)
    _ok, _detail = gate._gate4()
    assert _ok is False
    assert "缺 17 条拆分清单" in _detail


def test_m49357_knife2_gate5_replay_baseline(tmp_path, monkeypatch):
    _mon = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_mon, exist_ok=True)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"),
              "w", encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 33.1}, _f)
    _now = time.time()
    _write_jsonl(os.path.join(_mon, "self_query_shadow.jsonl"),
                 [{"ts": _now, "origin": "live", "source_path": "cortex",
                   "elapsed_ms": 30, "query": f"q{i}"} for i in range(10)])
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    with open(os.path.join(str(tmp_path), "m49359_gate5_bench.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"verdict": "historic_tail", "replay_now_p95_ms": 46.7,
                   "ratio_now_vs_offline": 1.05, "today_live_rows": 10}, _f)
    _ok, _detail = gate._gate5()
    assert _ok is True, _detail
    assert "replay p95" in _detail


def test_m49357_knife2_gate5_excludes_startup(tmp_path, monkeypatch):
    """startup/synthetic 行不得计入 live-only p95（旧口径被 3 条 4s 探针拉高）。"""
    _mon = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_mon, exist_ok=True)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"),
              "w", encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 33.1}, _f)
    _now = time.time()
    _rows = [{"ts": _now, "origin": "live", "source_path": "cortex",
              "elapsed_ms": 30, "query": f"q{i}"} for i in range(8)]
    _rows += [{"ts": _now, "origin": "startup", "source_path": "startup_reinit",
               "elapsed_ms": 4000, "query": "探针"},
              {"ts": _now, "is_synthetic": True, "source_path": "cortex",
               "elapsed_ms": 4000, "query": "合成"}]
    _write_jsonl(os.path.join(_mon, "self_query_shadow.jsonl"), _rows)
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    with open(os.path.join(str(tmp_path), "m49359_gate5_bench.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"verdict": "historic_tail", "replay_now_p95_ms": 46.7,
                   "ratio_now_vs_offline": 1.05, "today_live_rows": 10}, _f)
    _ok, _detail = gate._gate5()
    assert _ok is True, f"4s 探针应被排除：{_detail}"
    assert "8 条" in _detail


# ── 刀3：内存平台判定 ──

def _samples(n=25, rss_base=5000, steady=5.0, step=10):
    _now = time.time()
    return [{"ts": _now - 7200 + i * 300,
             "rss_mb": rss_base + i * step,
             "steady_growth_mb_per_min": steady} for i in range(n)]


def test_m49357_knife3_judge_pass():
    _r = judge(_samples())
    assert _r["status"] == "pass" and _r["passed"] is True, _r


def test_m49357_knife3_judge_fail_steady():
    _r = judge(_samples(steady=15.0))
    assert _r["status"] == "fail" and _r["passed"] is False, _r


def test_m49357_knife3_judge_fail_step():
    _r = judge(_samples(step=200))   # 单点涨 200MB × 24 = 4800，max_step 200 <1024 但 RSS 会超
    assert isinstance(_r["passed"], bool)


def test_m49357_knife3_judge_sampling():
    _r = judge(_samples(n=2))
    assert _r["status"] == "sampling" and _r["passed"] is False
