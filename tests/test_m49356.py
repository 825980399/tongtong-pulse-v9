"""493.56 批 · 离线 replay 质量基线 + 当日 shadow 达标判据 —— 回归测试。"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49355_s1_observe as s1  # noqa: E402
from tools.m49356_replay_eval import replay  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


# ── 刀3-1：离线 replay ──

def test_m49356_knife3_replay_class_counts(tmp_path):
    _p = str(tmp_path / "eval.jsonl")
    _write_jsonl(_p, [
        {"query": "肝的状态怎么样", "category": "03_器官状态"},
        {"query": "哪个器官订阅heart.beat", "category": "09_事件订阅"},
        {"query": "这个类是谁", "category": "10_代码指称"},
        {"query": "禁用了胃会怎样", "category": "07_模块效果"},
    ])
    _r = replay(_p)
    assert _r["rows"] == 4
    assert sum(_r["classes"].values()) == 4, "五分类总和必须等于样本数"
    assert 0.0 <= _r["substantive_rate_pct"] <= 100.0
    assert 0.0 <= _r["error_like_rate_pct"] <= 100.0
    assert "不是线上暴露率" in _r["note"]


def test_m49356_knife3_replay_missing_source():
    _r = replay(str(os.path.join(_ROOT, "tmp", "__no_such_eval__.jsonl")))
    assert _r.get("error") == "no_source"


# ── 刀3-2：当日 shadow 达标判据 ──

def test_m49356_knife3_today_gate_enough(tmp_path, monkeypatch):
    _p = str(tmp_path / "self_query_shadow.jsonl")
    _now = time.time()
    _write_jsonl(_p, [{"ts": _now, "answer_source": None, "query": f"q{i}",
                       "session_id": "s", "elapsed_ms": 10} for i in range(35)])
    monkeypatch.setattr(s1, "_SHADOW", _p)
    monkeypatch.setattr(s1, "_DATA_MON", str(tmp_path))
    _r = s1.observe()
    assert _r["today_rows"] == 35
    assert "够" in _r["today_gate"], _r["today_gate"]


def test_m49356_knife3_today_gate_short(tmp_path, monkeypatch):
    _p = str(tmp_path / "self_query_shadow.jsonl")
    _now = time.time()
    _write_jsonl(_p, [{"ts": _now, "answer_source": None, "query": f"q{i}",
                       "session_id": "s", "elapsed_ms": 10} for i in range(3)])
    monkeypatch.setattr(s1, "_SHADOW", _p)
    monkeypatch.setattr(s1, "_DATA_MON", str(tmp_path))
    _r = s1.observe()
    assert _r["today_rows"] == 3
    assert "不够" in _r["today_gate"] and "27" in _r["today_gate"], _r["today_gate"]
