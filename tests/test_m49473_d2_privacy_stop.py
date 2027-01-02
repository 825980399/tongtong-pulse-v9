# -*- coding: utf-8 -*-
"""★493.473 D2 隐私止血（D2a/D2b 默认值 + 行为回归）测试（tmp_path）。"""
from __future__ import annotations

import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.llm.call_recorder import LLMCallRecorder, sanitize_text


def test_d2_defaults_effective_and_untouched_old(monkeypatch):
    assert config.M49471_LLM_TRACE_PRIVACY is True
    assert config.ENABLE_LLM_TRACE_MATERIALIZE_PAIR is False
    assert config.M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE == 30
    assert config.M49471_LLM_TRACE_PII_PATTERNS is None
    assert config.LLM_TRACE_RETENTION_DAYS == 90
    assert config.LLM_TRACE_MAX_TEXT_LEN == 8000
    assert config.LLM_TRACE_SANITIZE is True


def test_d2_default_no_materialize_and_retention_30_and_pii(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_LLM_CALL_RECORDER", True)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 30)
    monkeypatch.setattr(config, "LLM_TRACE_SANITIZE", True)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PII_PATTERNS", None)
    monkeypatch.setattr(config, "M49468_JSON_BACKUP_MAX_MB", 64, raising=False)
    rec = LLMCallRecorder(base_dir=str(tmp_path / "tr1"))
    assert rec.materialize_pair_enabled() is False
    assert rec.retention_days() == 30
    assert rec.sanitize_enabled() is True
    fake_id = "0" * 17 + "X"
    prompt = f"联系电话13800138000 邮箱test@example.com 我叫张三 证件{fake_id}"
    tid = rec.record(origin="user_query", prompt=prompt,
                     response="好的 13812345678", model="m1", tokens=5,
                     duration=0.1, channel="c", status="success")
    assert tid
    base = tmp_path / "tr1"
    assert list(base.glob("calls_*.jsonl"))
    assert not list(base.glob("training_pairs_*.jsonl"))
    row = json.loads(list(base.glob("calls_*.jsonl"))[0].read_text(encoding="utf-8").splitlines()[0])
    blob = json.dumps(row, ensure_ascii=False)
    for raw in ("13800138000", "test@example.com", "张三",
                fake_id, "13812345678"):
        assert raw not in blob
    st = rec.stats()
    assert st["privacy_gate"] is True
    assert st["materialized"] == 0 and st["materialized_suppressed"] == 1
    # 默认规则命中脱敏
    s = sanitize_text("电话13800138000 邮箱test@example.com")
    assert "13800138000" not in s and "test@example.com" not in s


def test_d2_gate_off_legacy_behavior_regression(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", False)
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 30)
    monkeypatch.setattr(config, "LLM_TRACE_RETENTION_DAYS", 90)
    monkeypatch.setattr(config, "LLM_TRACE_SANITIZE", True)
    rec = LLMCallRecorder(base_dir=str(tmp_path / "tr2"))
    assert rec.materialize_pair_enabled() is True
    assert rec.retention_days() == 90  # 总门关忽略 override
    tid = rec.record(origin="user_query", prompt="手机13800138000",
                     response="好", model="m1", tokens=1, status="success")
    assert tid
    base = tmp_path / "tr2"
    assert list(base.glob("calls_*.jsonl"))
    assert list(base.glob("training_pairs_*.jsonl"))  # 旧默认物化
    row = json.loads(list(base.glob("calls_*.jsonl"))[0].read_text(encoding="utf-8").splitlines()[0])
    assert "13800138000" in row["prompt"]
    assert "privacy_gate" not in rec.stats()
