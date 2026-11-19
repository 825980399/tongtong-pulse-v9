"""493.55 批 · 门禁脚本修正（gate3 过滤 / gate6 字段 / gate5 基线）—— 回归测试。"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49353_cutover_gate as gate  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


def _mon(tmp_path):
    _p = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_p, exist_ok=True)
    return _p


# ── 刀1：gate3 四道过滤（不再灌水） ──

def test_m49355_knife1_gate3_filters_fake_rows(tmp_path, monkeypatch):
    _m = _mon(tmp_path)
    # ① 1113 工具代填（旧假复核）10 条
    _write_jsonl(os.path.join(_m, "eval_review_20261113.jsonl"),
                 [{"human_label": "true", "reviewed_by": "m49331_daily_review"}] * 10)
    # ② 49324 旧固定文件（文件名非 8 位日期）20 条
    _write_jsonl(os.path.join(_m, "eval_review_49324.jsonl"),
                 [{"human_label": "true", "reviewed_by": "human"}] * 20)
    # ③ void 行 10 条
    _write_jsonl(os.path.join(_m, "eval_review_20261114.jsonl"),
                 [{"human_label": "true", "reviewed_by": "xiaolin", "void": True}] * 10)
    # ④ 真正有效：1116 的 7 true + 3 partial
    #    ★493.57 刀2：新口径要求「来源真实 + 时间可追溯」，故补 answer_source/review_date
    #    ★493.58 刀6：还必须带 ts/proc_gen（review_date 不算），否则算静态快照
    _base = {"reviewed_by": "xiaolin", "answer_source": "live",
             "review_date": "20261116", "ts": 1794899000.0}
    _write_jsonl(os.path.join(_m, "eval_review_20261116.jsonl"),
                 [{**_base, "human_label": "true"}] * 7
                 + [{**_base, "human_label": "partial"}] * 3)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    _ok, _detail = gate._gate3()
    assert _ok is False, "10/90 不应达标"
    assert "样本 10/90" in _detail, _detail
    assert "15.0%" in _detail, f"error 应为 15%：{_detail}"
    assert "30.0%" in _detail, f"partial 应为 30%：{_detail}"
    assert "工具代填×10" in _detail and "void×10" in _detail


def test_m49355_knife1_gate3_accepts_real_rows(tmp_path, monkeypatch):
    _m = _mon(tmp_path)
    _write_jsonl(os.path.join(_m, "eval_review_20261116.jsonl"),
                 [{"human_label": "true", "reviewed_by": "xiaolin",
                   "answer_source": "live", "review_date": "20261116",
                   "ts": 1794899000.0}] * 10)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    _ok, _detail = gate._gate3()
    assert "样本 10/90" in _detail and "0.0%" in _detail


# ── 刀2：gate6 读 memory 子对象 ──

def test_m49355_knife2_gate6_memory_fields(tmp_path, monkeypatch):
    _m = _mon(tmp_path)
    with open(os.path.join(_m, "health_snapshot.json"), "w", encoding="utf-8") as _f:
        # ★493.68 刀1：gate6 现在要求「进程存活 + 快照新鲜 + proc_gen 可追溯」
        json.dump({"pid": os.getpid(), "proc_gen": "pidX@test",
                   "timestamp": time.time(),
                   "memory": {"uptime_sec": 7.5 * 86400,
                              "process_rss_mb": 3000}}, _f)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(gate, "_TMP", os.path.join(str(tmp_path), "tmp"))
    _ok, _detail = gate._gate6()
    assert _ok is True, _detail
    assert "7.5 天" in _detail and "3000MB" in _detail


def test_m49355_knife2_gate6_no_zero_anymore(tmp_path, monkeypatch):
    """旧实现读顶层 uptime_sec / memory_pressure.rss_mb → 恒 0；新实现应读到值。"""
    _m = _mon(tmp_path)
    with open(os.path.join(_m, "health_snapshot.json"), "w", encoding="utf-8") as _f:
        json.dump({"pid": os.getpid(), "proc_gen": "pidX@test",
                   "timestamp": time.time(),
                   "memory": {"uptime_sec": 3600, "process_rss_mb": 2048}}, _f)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(gate, "_TMP", os.path.join(str(tmp_path), "tmp"))
    _ok, _detail = gate._gate6()
    assert _ok is False, "1 小时不满足 7 天"
    # 关键：字段读到了（rss=2048 不再是 0；且不再报「缺 uptime/rss」）
    assert "2048MB" in _detail
    assert "缺 uptime/rss" not in _detail


# ── 刀3：gate5 影子基线 ──

def test_m49355_knife3_gate5_ratio_ok(tmp_path, monkeypatch):
    """★493.57 口径：基线 = replay p95；live-only = origin=live 的行。"""
    _m = _mon(tmp_path)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 100.0}, _f)
    _rows = [{"origin": "live", "source_path": "cortex",
              "elapsed_ms": 100, "answer_source": None} for _ in range(10)]
    _write_jsonl(os.path.join(_m, "self_query_shadow.jsonl"), _rows)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    with open(os.path.join(str(tmp_path), "m49359_gate5_bench.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"verdict": "historic_tail", "replay_now_p95_ms": 46.7,
                   "ratio_now_vs_offline": 1.05, "today_live_rows": 10}, _f)
    _ok, _detail = gate._gate5()
    assert _ok is True, _detail
    assert "1.00×" in _detail


def test_m49355_knife3_gate5_ratio_fail(tmp_path, monkeypatch):
    _m = _mon(tmp_path)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 100.0}, _f)
    _rows = [{"origin": "live", "source_path": "cortex",
              "elapsed_ms": 300, "answer_source": None} for _ in range(10)]
    _write_jsonl(os.path.join(_m, "self_query_shadow.jsonl"), _rows)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    _ok, _detail = gate._gate5()
    assert _ok is False, "3.00× 应 FAIL"
    assert "3.00×" in _detail


def test_m49355_knife3_gate5_missing_baseline(tmp_path, monkeypatch):
    _m = _mon(tmp_path)
    _write_jsonl(os.path.join(_m, "self_query_shadow.jsonl"), [])
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    _ok, _detail = gate._gate5()
    assert _ok is False
    assert "replay 基线缺失" in _detail
