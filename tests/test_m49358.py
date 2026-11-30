"""493.58 批 · replay 规则修正 + 门禁严格口径 + 内存 judge/归因 —— 回归测试。"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49353_cutover_gate as gate  # noqa: E402
from tools.m49356_replay_eval import _split_label  # noqa: E402
from tools.m49357_mem_platform import attribution, judge  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


# ── 刀1：规则修正（因果题 / 订阅题） ──

def test_m49358_knife1_causal_is_caliber_not_true_error():
    assert _split_label({"query": "人生的意义是什么", "category": "01_自我"},
                        "none", "causal_or_judgment_word")[0] == "口径错"


def test_m49358_knife1_subscribe_is_pending_not_reasonable():
    _lab, _why = _split_label({"query": "谁监听mouth", "category": "09_事件订阅"},
                              "code_path", "no_self_reference")
    assert _lab == "待人工复核", _why
    assert _split_label({"query": "订阅了哪些事件", "category": "09_事件订阅"},
                        "none", "no_self_reference")[0] == "待人工复核"


def test_m49358_knife1_plain_no_self_ref_still_reasonable():
    assert _split_label({"query": "副作用是什么", "category": "03_器官状态"},
                        "none", "no_self_reference")[0] == "合理拒答"


def test_m49358_knife1_human_label_empty(tmp_path):
    """human_label 必须留空（路灯不代填）；★493.60 写 tmp_path 不覆盖真 split。"""
    from tools.m49356_replay_eval import split_17
    _r = split_17(out_dir=str(tmp_path))
    if _r.get("error"):
        import pytest
        pytest.skip("eval 样本缺失")
    _rows = [json.loads(_l) for _l in open(_r["split_path"], encoding="utf-8")
             if _l.strip()]
    assert _rows and all(not str(x.get("human_label") or "").strip() for x in _rows)
    assert _r["human_labeled"] == 0 and _r["human_verdict"] == "pending"


# ── 刀2：gate4 只认 human ──

def _gate4_env(tmp_path, monkeypatch, human_n: int, reviewer: str = "xiaolin"):
    import config
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(config, "M49345_FASTPATH_GRAY_PERCENT", 100)
    _split = os.path.join(str(tmp_path), "m49357_replay_17_split.jsonl")
    _rows = []
    for _i in range(17):
        _rows.append({"human_label": "合理拒答" if _i < human_n else "",
                      "reviewed_by": reviewer if _i < human_n else ""})
    _write_jsonl(_split, _rows)
    with open(os.path.join(str(tmp_path), "m49357_replay_quality.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"passed": True, "split_path": _split,
                   "true_error_rate_pct": 1.33}, _f)
    return _split


def test_m49358_knife2_gate4_no_human_fail(tmp_path, monkeypatch):
    _gate4_env(tmp_path, monkeypatch, human_n=0)
    _ok, _detail = gate._gate4()
    assert _ok is False
    assert "human_label 未覆盖 0/17" in _detail and "auto 不得放行" in _detail


def test_m49358_knife2_gate4_full_human_pass(tmp_path, monkeypatch):
    _gate4_env(tmp_path, monkeypatch, human_n=17)
    _ok, _detail = gate._gate4()
    assert _ok is True, _detail
    assert "人工标签质量通过" in _detail


def test_m49358_knife2_gate4_self_reviewer_fail(tmp_path, monkeypatch):
    _gate4_env(tmp_path, monkeypatch, human_n=17, reviewer="路灯")
    _ok, _detail = gate._gate4()
    assert _ok is False
    assert "reviewed_by 无效" in _detail


# ── 刀3：gate5 strict live ──

def _gate5_env(tmp_path, monkeypatch, rows):
    _mon = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_mon, exist_ok=True)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 33.0}, _f)
    _write_jsonl(os.path.join(_mon, "self_query_shadow.jsonl"), rows)
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))


def test_m49358_knife3_gate5_excludes_origin_none(tmp_path, monkeypatch):
    _now = time.time()
    _rows = [{"ts": _now, "origin": "live", "source_path": "cortex",
              "elapsed_ms": 291} for _ in range(26)]
    _rows += [{"ts": _now, "origin": None, "source_path": "offline_local",
               "elapsed_ms": 50} for _ in range(30)]
    _gate5_env(tmp_path, monkeypatch, _rows)
    _ok, _detail = gate._gate5()
    assert _ok is False, "291/33 = 8.8× 应 FAIL"
    assert "8.8" in _detail or "8.79" in _detail, _detail
    assert "origin=None 30" in _detail


def test_m49358_knife3_gate5_non_cortex_excluded(tmp_path, monkeypatch):
    _now = time.time()
    _rows = [{"ts": _now, "origin": "live", "source_path": "offline_local",
              "elapsed_ms": 50} for _ in range(10)]
    _gate5_env(tmp_path, monkeypatch, _rows)
    _ok, _detail = gate._gate5()
    assert _ok is False
    assert "strict live 样本 0 条" in _detail


# ── 刀4：judge 不假 PASS ──

def test_m49358_knife4_judge_no_steady_sample_not_pass():
    _now = time.time()
    # 25 点、2h、RSS 5000，但 steady 全 None（ramp 期）→ 不得 PASS
    _s = [{"ts": _now - 7200 + i * 300, "rss_mb": 5000,
           "steady_growth_mb_per_min": None} for i in range(25)]
    _r = judge(_s)
    assert _r["passed"] is False, _r
    assert _r["status"] == "invalid_steady", _r
    assert _r["steady_samples"] == 0


def test_m49358_knife4_judge_enough_steady_pass():
    _now = time.time()
    _s = [{"ts": _now - 7200 + i * 300, "rss_mb": 5000 + i,
           "steady_growth_mb_per_min": 5.0} for i in range(25)]
    _r = judge(_s)
    assert _r["passed"] is True and _r["status"] == "pass", _r
    assert _r["steady_samples"] == 25


def test_m49358_knife4_judge_steady_over_limit_fail():
    _now = time.time()
    _s = [{"ts": _now - 7200 + i * 300, "rss_mb": 5000,
           "steady_growth_mb_per_min": 16.0} for i in range(25)]
    _r = judge(_s)
    assert _r["status"] == "fail" and _r["passed"] is False


# ── 刀5：真 heap 归因 ──

def test_m49358_knife5_attribution_three_blocks():
    _r = attribution()
    assert "python_heap_gc_mb" in _r and "image_mb" in _r
    assert "native_undetermined_mb" in _r
    assert "rss_minus_heap_mb" not in _r, "不得再把 rss−image 当 Python heap"
    assert "heap_minus_gc_mb" not in _r
    assert any("归属未定" in _d for _d in _r["directions"])
