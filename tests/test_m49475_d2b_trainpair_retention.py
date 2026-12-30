# -*- coding: utf-8 -*-
"""★493.475 WP-E（D2b）：training_pairs_*.jsonl 30 天保留、dry-run、双分支互不饿死、失败回滚（tmp）。"""
from __future__ import annotations

import json
import logging
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.llm.call_recorder import LLMCallRecorder


def _mk_trace(base, prefix, day, content, age_days, now):
    os.makedirs(base, exist_ok=True)
    p = os.path.join(str(base), f"{prefix}_{day}.jsonl")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(content + "\n")
    _ts = now - age_days * 86400.0
    os.utime(p, (_ts, _ts))
    return p


def test_d2b_trainpair_retention_gate_dry_run_and_audit(tmp_path, monkeypatch, caplog):
    assert getattr(config, "M49474_LLM_TRACE_TRAINPAIR_RETENTION_DAYS") == 30
    assert getattr(config, "M49474_TRACE_CLEANUP_DRY_RUN") is True
    monkeypatch.setattr(config, "M49474_LLM_TRACE_TRAINPAIR_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", True)
    now = 1800000000.0
    _marker = "SECRET_TRAINPAIR_PII_493475"
    base = tmp_path / "traces"
    old_tp = _mk_trace(base, "training_pairs", "20260101",
                       json.dumps({"input": _marker, "output": "out"}), 40, now)
    new_tp = _mk_trace(base, "training_pairs", "20261225",
                       json.dumps({"input": "new", "output": "out"}), 1, now)
    old_calls = _mk_trace(base, "calls", "20260101",
                          json.dumps({"prompt": _marker}), 40, now)
    new_calls = _mk_trace(base, "calls", "20261225",
                          json.dumps({"prompt": "new"}), 1, now)
    rec = LLMCallRecorder(base_dir=str(base))
    caplog.clear()
    with caplog.at_level(logging.INFO):
        rec._rotate(now)
    # 既有 calls 行为不变（总门开 30 天保留，回调仍清理旧 calls）
    assert not os.path.exists(old_calls) and os.path.exists(new_calls)
    # dry-run=True：training_pairs 只计数不删，审计留痕
    assert os.path.exists(old_tp), "dry-run 默认不得删除训练对"
    audit = rec._m49474_last_cleanup_audit
    assert audit["trainpair_dry_run"] is True
    assert audit["trainpair_gate"] is True
    assert audit["trainpair_candidates"] == 1
    assert audit["trainpair_deleted"] == 0
    assert audit["trainpair_candidate_bytes"] > 0
    assert audit["calls_deleted"] >= 1 and audit["calls_bytes"] > 0
    # stats 可读审计，且不含训练对全文/PII
    st_audit = rec.stats()["m49474_cleanup_audit"]
    assert st_audit["trainpair_candidates"] == 1
    assert _marker not in json.dumps(st_audit, ensure_ascii=False)
    assert _marker not in caplog.text
    # 同一 _last_rotate_day 只触发一次
    old_tp_same_day = _mk_trace(base, "training_pairs", "20260102",
                                json.dumps({"input": _marker}), 40, now)
    rec._rotate(now)
    assert os.path.exists(old_tp_same_day), "同日重复调用不应再次清理"
    os.remove(old_tp_same_day)
    # dry-run=False + 总门开 ⇒ 实际删除超期训练对，未超保留
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", False)
    rec._last_rotate_day = ""
    caplog.clear()
    with caplog.at_level(logging.INFO):
        rec._rotate(now)
    assert not os.path.exists(old_tp) and os.path.exists(new_tp)
    audit2 = rec._m49474_last_cleanup_audit
    assert audit2["trainpair_dry_run"] is False
    assert audit2["trainpair_deleted"] == 1
    assert audit2["trainpair_deleted_bytes"] > 0
    assert _marker not in caplog.text
    assert _marker not in json.dumps(audit2, ensure_ascii=False)
    # 总门关 + dry-run=False：training_pairs 不删；calls 旧行为（90 天）仍照旧
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", False)
    old_tp_gate = _mk_trace(base, "training_pairs", "20260103",
                            json.dumps({"input": _marker}), 40, now)
    old_calls90 = _mk_trace(base, "calls", "20260103",
                            json.dumps({"prompt": "old90"}), 100, now)
    rec._last_rotate_day = ""
    rec._rotate(now + 2 * 86400.0)
    assert os.path.exists(old_tp_gate), "总门关不得删除训练对"
    assert not os.path.exists(old_calls90), "calls 旧保留期行为应保持不变"
    audit3 = rec._m49474_last_cleanup_audit
    assert audit3["trainpair_gate"] is False
    assert audit3["trainpair_candidates"] >= 1
    assert audit3["trainpair_deleted"] == 0
    # ★493.475补正 P2-1：calls 保留天数=0 不得饿死 training_pairs 分支
    monkeypatch.setattr(config, "LLM_TRACE_RETENTION_DAYS", 0)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 0)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", True)
    old_tp_zero = _mk_trace(base, "training_pairs", "20260105",
                            json.dumps({"input": _marker}), 40, now)
    new_tp_zero = _mk_trace(base, "training_pairs", "20261226",
                            json.dumps({"input": "fresh"}), 1, now)
    old_calls_zero = _mk_trace(base, "calls", "20260105",
                               json.dumps({"prompt": "stay"}), 40, now)
    rec._last_rotate_day = ""
    rec._rotate(now)
    assert rec.retention_days() == 0
    assert os.path.exists(old_tp_zero), "retention=0 + dry-run 只计数不删"
    assert os.path.exists(old_calls_zero), "retention=0 时 calls 不清理"
    a0 = rec._m49474_last_cleanup_audit
    assert a0["trainpair_dry_run"] is True
    assert a0["trainpair_candidates"] >= 1
    assert a0["trainpair_deleted"] == 0
    assert a0["calls_deleted"] == 0
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", False)
    rec._last_rotate_day = ""
    rec._rotate(now)
    assert not os.path.exists(old_tp_zero), "retention=0 时 training_pairs 仍独立清理"
    assert os.path.exists(new_tp_zero)
    assert os.path.exists(old_calls_zero), "calls 保留天数 0 仍不删 calls"
    a1 = rec._m49474_last_cleanup_audit
    assert a1["trainpair_deleted"] >= 1 and a1["calls_deleted"] == 0


def test_d2b_branches_not_starved_and_failure_rolls_back_day(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "M49474_LLM_TRACE_TRAINPAIR_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "M49474_TRACE_CLEANUP_DRY_RUN", False)
    now = 1800000000.0
    base = tmp_path / "traces"
    rec = LLMCallRecorder(base_dir=str(base))
    orig_calls = rec._m49474_rotate_calls
    orig_tp = rec._m49474_rotate_training_pairs
    # calls 分支故障 ⇒ training_pairs 分支照常删除（互不饿死）+ 回滚当日标记
    old_tp = _mk_trace(base, "training_pairs", "20260101",
                       json.dumps({"input": "x"}), 40, now)
    def _boom_calls(*a, **k):
        raise RuntimeError("calls boom")
    monkeypatch.setattr(rec, "_m49474_rotate_calls", _boom_calls)
    rec._last_rotate_day = "PREV"
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        rec._rotate(now)
    assert not os.path.exists(old_tp), "calls 分支失败不得饿死 training_pairs 分支"
    assert rec._last_rotate_day == "PREV", "失败必须回滚当日去重标记"
    assert rec._m49474_last_cleanup_audit["trainpair_deleted"] == 1
    # training_pairs 分支故障 ⇒ calls 分支照常删除 + 回滚标记
    monkeypatch.setattr(rec, "_m49474_rotate_calls", orig_calls)
    old_calls = _mk_trace(base, "calls", "20260102",
                          json.dumps({"prompt": "x"}), 40, now)
    def _boom_tp(*a, **k):
        raise RuntimeError("tp boom")
    monkeypatch.setattr(rec, "_m49474_rotate_training_pairs", _boom_tp)
    rec._last_rotate_day = "PREV"
    rec._rotate(now)
    assert not os.path.exists(old_calls), "training_pairs 分支失败不得饿死 calls 分支"
    assert rec._last_rotate_day == "PREV"
    # 恢复后，同一/次日重试可正常清理（两分支都不受上次失败拖累）
    monkeypatch.setattr(rec, "_m49474_rotate_training_pairs", orig_tp)
    old_tp2 = _mk_trace(base, "training_pairs", "20260104",
                        json.dumps({"input": "y"}), 40, now)
    rec._last_rotate_day = "PREV"
    rec._rotate(now + 86400.0)
    assert not os.path.exists(old_tp2)
    assert rec._last_rotate_day == rec._day_str(now + 86400.0)
