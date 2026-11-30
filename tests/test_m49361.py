"""493.61 批 · 90 答案重生成 + legacy 快照 + Cortex 真答 + 冷启动 + tracemalloc + auto_commit。"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ── 刀1：90 条 actual_answer 非空 ──

def test_m49361_knife1_answers_filled():
    _p = os.path.join(_ROOT, "data", "monitor", "eval_review_20261118.jsonl")
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("eval_review 缺失（data gitignored）")
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    assert len(_rows) == 90
    _empty = [r for r in _rows
              if not (r.get("actual_answer") or {}).get("answer")]
    assert not _empty, f"{len(_empty)} 条答案仍为空"
    # ★493.64：星轨已回填 human_label（true/false/partial），这里只校验「无非法标签」；
    #   刀4-B 重造的 #19/#58 两条 human_label 被清空待复评，属预期。
    _labels = {"", "true", "false", "partial"}
    assert all(str(r.get("human_label") or "").strip() in _labels for r in _rows)
    assert all("auto_label" not in r for r in _rows)
    assert {r.get("answer_source") for r in _rows} == {"replay", "constructed"}


def test_m49361_knife1_split_untouched():
    _p = os.path.join(_ROOT, "tmp", "m49357_replay_17_split.jsonl")
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("split 缺失")
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    assert len(_rows) == 17
    assert sum(1 for r in _rows if str(r.get("human_label") or "").strip()) == 17


# ── 刀2：legacy 读启动快照（不硬编码 784） ──

def test_m49361_knife2_legacy_from_snapshot():
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _v = int(getattr(_f, "_m49361_legacy_rejected", -1))
    assert _v >= 0, "必须读到快照（读不到应为 0，不是 -1）"
    assert _v != 784, f"不得再是硬编码 784（实际读 {_v}）"
    _src = open(os.path.join(_ROOT, "nucleus", "field", "InfoField.py"),
                encoding="utf-8").read()
    assert "_m49361_read_legacy_rejected" in _src
    assert "l2_legacy_unattributed" not in _src, "旧的 PULSE_LAYER 硬编码键应已去掉"


# ── 刀3：Cortex 真答 / A/B 明确 out_of_scope ──

def test_m49361_knife3_cortex_real_relation():
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    _r = f("Cortex连肝")
    assert _r.get("action_id") == "module.relation", _r.get("action_id")
    _a = str(_r.get("answer") or "")
    assert "模块" in _a and "器官" in _a, _a
    assert "没解析成" not in _a, "不得再用含糊拒答"


def test_m49361_knife3_placeholder_out_of_scope():
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    _r = f("A跟B有关系吗")
    assert _r.get("action_id") == "out_of_scope", _r.get("action_id")
    assert "能力边界" in str(_r.get("answer") or "")


# ── 刀4：预热后首调 ≤1s ──

def test_m49361_knife4_warmup_then_first_call_fast():
    from nucleus.self_index.fastpath import (
        self_query_fastpath_explain as f, warmup_m49361)
    _w = warmup_m49361()
    assert "elapsed_ms" in _w or _w.get("already"), _w
    _t = time.perf_counter()
    _r = f("叫我什么")
    _ms = (time.perf_counter() - _t) * 1000
    assert _ms <= 1000, f"预热后首调 {_ms:.0f}ms > 1000ms"
    assert _r.get("action_id") == "self.identity"


# ── 刀5：tracemalloc 降频 + 护栏 + off 开关 ──

def test_m49361_knife5_tracemalloc_guards():
    _p = os.path.join(_ROOT, "organs", "core", "PulseMetricsCollector.py")
    _src = open(_p, encoding="utf-8").read()
    assert "M49361_TM_INTERVAL_SEC" in _src and "600.0" in _src, "必须降频到 10min"
    assert "prev_timeout" in _src, "必须有上轮超时跳过护栏"
    assert "snapshot_timeout" in _src, "必须检测单次 take_snapshot 超时"
    assert "mode_off" in _src, "必须有 M339_TRACEMALLOC_MODE=off 开关"
    assert "M49361_TM_HEAP_SKIP_MB" in _src and "9000.0" in _src


# ── 刀6：file 单数 + 待收口标记 ──

def test_m49361_knife6_file_singular(tmp_path):
    from tools.evolution import auto_commit_own_patches as acp
    _p = tmp_path / "patch_history.json"
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump([{"id": "p1", "applied": True, "file": "organs/body/PulseLiver.py"}],
                  _f)
    _orig = acp.PATCH_HISTORY_REL
    try:
        acp.PATCH_HISTORY_REL = str(_p)
        _m = acp.load_applied_basenames()
        assert "PulseLiver.py" in _m, f"file 单数字段未被识别：{_m}"
        assert _m["PulseLiver.py"] == ["p1"]
    finally:
        acp.PATCH_HISTORY_REL = _orig


def test_m49361_knife6_mark_and_consume(tmp_path, monkeypatch):
    from tools.evolution import auto_commit_own_patches as acp
    _marker = str(tmp_path / "pending_commit_marker.json")
    monkeypatch.setattr(acp, "_PENDING_MARKER", _marker)
    _r = acp.mark_pending(["organs/body/PulseLiver.py", "nucleus/x.py"], ["p9"])
    assert _r["marked"] == 2
    _got = acp.consume_marker()
    assert _got == {"PulseLiver.py", "x.py"}, _got
    assert not os.path.isfile(_marker), "消费后标记应清除"
