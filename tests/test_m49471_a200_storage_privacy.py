# -*- coding: utf-8 -*-
"""★493.471 A200 WP3/WP4 存储隐私边界单测（全部 tmp_path，不写生产目录）。"""
from __future__ import annotations

import gzip
import json
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from tools import m447_disk_cleanup as cleanup




def _m49475_salt_file(tmp_path, name="salt_v1.bin", byte=b"S"):
    _p = tmp_path / name
    _b = byte if isinstance(byte, (bytes, bytearray)) else bytes([byte])
    _p.write_bytes((bytes(_b) * 32)[:32])
    return _p


def _m49475_set_salt(monkeypatch, tmp_path, name="salt_v1.bin", byte=b"S"):
    _p = _m49475_salt_file(tmp_path, name=name, byte=byte)
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", str(_p))
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_VERSION", "v1")
    monkeypatch.setattr(config, "M49474_PAIRS_TIERING", False)
    return _p


def _now_20261229():
    return time.mktime((2026, 12, 29, 12, 0, 0, 0, 0, -1))


def _pair_line(i=0):
    return json.dumps({
        "pulse_id": f"pulse:p{i}", "type": "emit", "organ": "心脏",
        "event_type": "heart.beat", "ts": 1798473603.0 + i, "seq": i,
        "target_organ": "大脑皮层", "amplitude": 1.0,
        "correlation_id": f"cid-join-{i}",
        "user_question": "我的手机号是多少 13800138000",
        "user_name": "张三",
        "content": "私密对话内容不应明文保留",
        "text": "很长的一段正文" * 80,
        "model": "m1", "matched_organs": ["心脏"], "layer": "L3",
    }, ensure_ascii=False)


def _write_pairs(root, day, lines):
    d = os.path.join(root, "data", "monitor")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f"pulse_pairs_{day}.jsonl")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        for ln in lines:
            f.write(ln + "\n")
    return p


def test_wp3_plan_retention_window_and_boundary(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "PULSE_PAIRS_RETENTION_DAYS", 14)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", False)
    now = _now_20261229()
    for day in ("20261229", "20261216", "20261215", "20261201"):
        _write_pairs(tmp_path, day, [_pair_line()])
    items = cleanup.m49471_pairs_plan(now=now, root=str(tmp_path))
    days = sorted(it["day"] for it in items)
    assert days == ["20261201", "20261215"]  # 20261216=age13 窗口内, 20261215=age14 窗口外
    assert all(it["category"] == "pulse_pairs_archive" for it in items)
    assert all(it["in_window"] is False for it in items)
    # 边界：50 字节小文件同样按日期判定
    p_small = os.path.join(tmp_path, "data", "monitor",
                           "pulse_pairs_20261215.jsonl")
    os.remove(p_small)
    with open(p_small, "w", encoding="utf-8") as f:
        f.write(_pair_line()[:50])
    assert os.path.getsize(p_small) == 50
    items2 = cleanup.m49471_pairs_plan(now=now, root=str(tmp_path))
    assert "20261215" in [it["day"] for it in items2]


def test_wp3_dry_run_apply_sanitize_and_join(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "PULSE_PAIRS_RETENTION_DAYS", 14)
    _salt_path = _m49475_set_salt(monkeypatch, tmp_path)
    now = _now_20261229()
    in_win = _write_pairs(tmp_path, "20261229", [_pair_line(9)])
    out_win = _write_pairs(tmp_path, "20261201", [_pair_line(1), _pair_line(2)])
    out_text_before = open(out_win, encoding="utf-8").read()

    # dry-run：只出计划，不压不删不写清单（APPLY 仍为默认 False 也可 dry-run）
    r_dry = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=False, dry_run=True, root=str(tmp_path))
    assert r_dry["planned"] == 1 and r_dry["archived"] == 0
    assert os.path.isfile(out_win) and not os.path.exists(out_win + ".gz")
    assert os.path.isfile(in_win)
    assert r_dry["report"] == ""

    # APPLY（★493.475补正：正例显式开 APPLY 闸；生产默认仍 False）
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    r = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r["archived"] == 1 and r["failed"] == 0
    assert not os.path.exists(out_win)
    gz = out_win + ".gz"
    assert os.path.isfile(gz)
    assert os.path.isfile(in_win) and not os.path.exists(in_win + ".gz")
    with gzip.open(gz, "rt", encoding="utf-8") as f:
        lines = [json.loads(x) for x in f if x.strip()]
    assert len(lines) == 2  # 行数不丢
    assert [x["correlation_id"] for x in lines] == ["cid-join-1", "cid-join-2"]
    raw_hashes = []
    for x in lines:
        raw_hashes.append(x["user_question"])
        assert x["user_question"].startswith("m49471_sha256:")
        assert x["user_name"].startswith("m49471_sha256:")
        assert x["content"].startswith("m49471_sha256:")
        assert "私密对话内容" not in json.dumps(x, ensure_ascii=False)
        assert "13800138000" not in json.dumps(x, ensure_ascii=False)
        assert "张三" not in json.dumps(x, ensure_ascii=False)
        assert "truncated:" in x["text"]
        assert len(x["text"]) < 1000
        assert x["model"] == "m1" and x["type"] == "emit"
        assert x["organ"] == "心脏" and x["ts"] > 0
    # 稳定盐：同值 hash 一致；不同盐不同
    assert raw_hashes[0] == cleanup.m49471_hash_text(
        "我的手机号是多少 13800138000", salt_file=str(_salt_path))
    _salt2 = _m49475_salt_file(tmp_path, name="salt_v2.bin", byte=b"X")
    assert raw_hashes[0] != cleanup.m49471_hash_text(
        "我的手机号是多少 13800138000", salt_file=str(_salt2))
    # 原明文文件内容已被消费（删除），且报告落 data/reports
    assert out_text_before.startswith("{")
    assert r["report"] and os.path.isfile(r["report"])
    assert "/data/reports/" in r["report"].replace("\\", "/")
    with open(r["report"], encoding="utf-8") as f:
        doc = json.load(f)
    assert doc["archived"] == 1 and doc["results"][0]["lines_archived"] == 2


def test_wp3_failure_keeps_plaintext_and_reports(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "PULSE_PAIRS_RETENTION_DAYS", 14)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    _m49475_set_salt(monkeypatch, tmp_path)
    now = _now_20261229()
    out_win = _write_pairs(tmp_path, "20261201", [_pair_line(1)])
    real_replace = cleanup.os.replace

    def bad_replace(src, dst):
        if str(dst).endswith(".gz"):
            raise OSError("simulated replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr(cleanup.os, "replace", bad_replace)
    r = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r["failed"] == 1 and r["archived"] == 0
    assert os.path.isfile(out_win)  # 原明文未删
    assert not os.path.exists(out_win + ".gz")
    assert r["report"] and os.path.isfile(r["report"])
    with open(r["report"], encoding="utf-8") as f:
        doc = json.load(f)
    assert doc["failed"] == 1 and doc["results"][0]["status"] == "failed"


def test_wp3_gate_off_old_plan_and_daily_entry(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", False)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", False)
    now = _now_20261229()
    for day in ("20261102", "20261201", "20261229"):
        _write_pairs(tmp_path, day, [_pair_line()])
    items = cleanup.plan(now=now, root=str(tmp_path))
    # ★493.475 WP-A 适配：总门关时旧 PAIRS_KEEP 删除分支 fail-closed，pairs 不进删除计划
    pairs = [it for it in items if it["category"] == "pulse_pairs"]
    assert pairs == []
    assert not any(it["category"] in ("pulse_pairs", "pulse_pairs_archive",
                                      "pulse_pairs_keep") for it in items)
    assert not any(it["category"] == "pulse_pairs_archive" for it in items)
    d = cleanup.m49471_daily_entry(now=now, root=str(tmp_path))
    assert d["enabled"] is False and d["status"] == "disabled"


# ================================================================ WP4
def test_wp4_gate_on_no_materialize_and_pii_redaction(monkeypatch, tmp_path, caplog):
    from nucleus.llm.call_recorder import LLMCallRecorder, sanitize_text
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False)
    monkeypatch.setattr(config, "LLM_TRACE_SANITIZE", True)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 0)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PII_PATTERNS", None)
    rec = LLMCallRecorder(base_dir=str(tmp_path / "traces"))
    assert rec.retention_days() == 90
    fake_id = "0" * 17 + "X"
    prompt = f"我手机13800138000 邮箱test.user@example.com 我叫张三，身份证{fake_id}"
    tid = rec.record(origin="user_query", prompt=prompt, response="收到 13812345678",
                     model="m1", tokens=12, duration=0.5, channel="ch1",
                     status="success", correlation_id="cid-wp4-1")
    assert tid
    base = tmp_path / "traces"
    calls = list(base.glob("calls_*.jsonl"))
    assert len(calls) == 1
    lines = [json.loads(x) for x in calls[0].read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(lines) == 1
    row = lines[0]
    assert row["model"] == "m1" and row["tokens"] == 12
    assert row["duration"] == 0.5 and row["channel"] == "ch1"
    assert row["status"] == "success" and row["correlation_id"] == "cid-wp4-1"
    blob = json.dumps(row, ensure_ascii=False)
    for raw in ("13800138000", "13812345678", "test.user@example.com",
                fake_id, "张三"):
        assert raw not in blob
    assert "[PII:PHONE]" in blob and "[PII:EMAIL]" in blob
    assert "[PII:ID_CARD]" in blob and "[PII:NAME]" in blob
    assert not list(base.glob("training_pairs_*.jsonl"))
    st = rec.stats()
    assert st["privacy_gate"] is True
    assert st["materialized"] == 0 and st["materialized_suppressed"] == 1
    assert st["last_suppressed_pair_meta"]["trace_id"] == tid

    # 显式开物化才写训练对
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", True)
    tid2 = rec.record(origin="user_query", prompt="正常问题", response="正常回答",
                      model="m1", tokens=3, status="success")
    assert tid2
    assert list(base.glob("training_pairs_*.jsonl"))
    assert rec.stats()["materialized"] == 1

    # 规则配置化
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PII_PATTERNS",
                        [("secret", r"秘密\d+", "[PII:SECRET]")])
    s = sanitize_text("秘密123 13800138000")
    assert "秘密123" not in s and "[PII:SECRET]" in s
    assert "13800138000" in s  # 自定义规则替换默认规则


def test_wp4_gate_off_legacy_behavior_and_sanitize_warning(monkeypatch, tmp_path, caplog):
    from nucleus.llm.call_recorder import LLMCallRecorder, sanitize_text
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", False)
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False)
    monkeypatch.setattr(config, "LLM_TRACE_RETENTION_DAYS", 90)
    monkeypatch.setattr(config, "LLM_TRACE_SANITIZE", True)
    # 旧 sanitize 不变：PII 不脱敏，凭证仍脱敏
    old = sanitize_text("13800138000 test@example.com sk-abcdefghijklmnop")
    assert "13800138000" in old and "test@example.com" in old
    assert "sk-abcdefghijklmnop" not in old
    rec = LLMCallRecorder(base_dir=str(tmp_path / "old_traces"))
    assert rec.retention_days() == 90
    tid = rec.record(origin="user_query", prompt="问13800138000",
                     response="答", model="m1", tokens=1, status="success")
    assert tid
    base = tmp_path / "old_traces"
    assert list(base.glob("calls_*.jsonl"))
    assert list(base.glob("training_pairs_*.jsonl"))  # 总门关：旧默认仍物化
    st = rec.stats()
    assert "privacy_gate" not in st

    # 总门开 + SANITIZE=False：显式关闭并告警
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "LLM_TRACE_SANITIZE", False)
    rec2 = LLMCallRecorder(base_dir=str(tmp_path / "off_traces"))
    with caplog.at_level("WARNING"):
        tid2 = rec2.record(origin="user_query", prompt="手机13800138000",
                           response="好", model="m1", tokens=1, status="success")
    assert tid2
    assert any("LLM_TRACE_SANITIZE=False" in (r.getMessage() or "")
               for r in caplog.records)
    row2 = json.loads(list((tmp_path / "off_traces").glob("calls_*.jsonl"))[0]
                      .read_text(encoding="utf-8").splitlines()[0])
    assert "13800138000" in row2["prompt"]
    assert row2["sanitize_enabled"] is False


def test_wp4_retention_override_and_rotate_tmp_only(monkeypatch, tmp_path):
    from nucleus.llm.call_recorder import LLMCallRecorder, convert_calls_to_training_pairs
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "LLM_TRACE_RETENTION_DAYS", 90)
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False)
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 0)
    rec = LLMCallRecorder(base_dir=str(tmp_path / "r0"))
    assert rec.retention_days() == 90
    assert config.LLM_TRACE_RETENTION_DAYS == 90
    monkeypatch.setattr(config, "M49471_LLM_TRACE_RETENTION_DAYS_OVERRIDE", 1)
    rec1 = LLMCallRecorder(base_dir=str(tmp_path / "r1"))
    assert rec1.retention_days() == 1
    # 时间轮转：仅删 tmp 内过期 calls 文件
    old_f = tmp_path / "r1" / "calls_20200101.jsonl"
    new_f = tmp_path / "r1" / "calls_29991231.jsonl"
    old_f.parent.mkdir(parents=True, exist_ok=True)
    old_f.write_text("{}\n", encoding="utf-8")
    new_f.write_text("{}\n", encoding="utf-8")
    old_ts = time.time() - 10 * 86400
    os.utime(old_f, (old_ts, old_ts))
    rec1._rotate(time.time())
    assert not old_f.exists() and new_f.exists()
    # 总门关：override 不生效（保留期仍 90）
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", False)
    rec_off = LLMCallRecorder(base_dir=str(tmp_path / "r2"))
    assert rec_off.retention_days() == 90
    # 显式转换工具仍可运行（不受 MATERIALIZE 开关拦截）
    src = tmp_path / "src_calls.jsonl"
    src.write_text(json.dumps({
        "trace_id": "t1", "ts": time.time(), "origin": "user_query",
        "prompt": "问", "response": "答", "status": "success",
        "model": "m1", "channel": "c", "prompt_version": "v1",
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    out = tmp_path / "out_pairs.jsonl"
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    n = convert_calls_to_training_pairs(str(src), str(out))
    assert n == 1 and out.is_file()


# ================================================================ P1-8 补正：总门入口强制
def test_wp3_gate_off_direct_entry_refuses(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", False)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    _m49475_set_salt(monkeypatch, tmp_path)
    now = _now_20261229()
    p = _write_pairs(tmp_path, "20261201", [_pair_line(1)])
    before = open(p, encoding="utf-8").read()
    r = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r.get("gate") is False and r.get("disabled") is True
    assert r.get("planned") == 0 and r.get("archived") == 0 and r.get("results") == []
    r2 = cleanup.m49471_archive_and_sanitize_file(
        p, root=str(tmp_path), apply=True, now=now)
    assert r2["status"] == "disabled" and r2["error"] == "gate_off"
    assert os.path.isfile(p) and not os.path.exists(p + ".gz")
    assert open(p, encoding="utf-8").read() == before
    # 总门开 + APPLY 开正常归档
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    r3 = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r3.get("gate") is True and r3.get("archived") == 1
    assert not os.path.exists(p) and os.path.isfile(p + ".gz")


# ================================================================ P2-1 补正：correlation_id 透传
def test_wp4_correlation_id_passthrough_and_gate_off_format(monkeypatch, tmp_path):
    from nucleus.llm.call_recorder import LLMCallRecorder
    from organs.body.PulseLung import PulseLung
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", True)
    monkeypatch.setattr(config, "ENABLE_LLM_TRACE_MATERIALIZE_PAIR", False)
    rec = LLMCallRecorder(base_dir=str(tmp_path / "t1"))
    tid = rec.record(origin="user_query", prompt="q", response="r",
                     model="m", tokens=1, status="success",
                     correlation_id="cid-x")
    assert tid
    row = json.loads(list((tmp_path / "t1").glob("calls_*.jsonl"))[0]
                     .read_text(encoding="utf-8").splitlines()[0])
    assert row["correlation_id"] == "cid-x"
    assert row["model"] == "m" and row["tokens"] == 1 and row["status"] == "success"
    # 总门关：旧记录格式不新增 correlation_id 键
    monkeypatch.setattr(config, "M49471_LLM_TRACE_PRIVACY", False)
    rec_off = LLMCallRecorder(base_dir=str(tmp_path / "t0"))
    rec_off.record(origin="user_query", prompt="q", response="r",
                   model="m", tokens=1, status="success",
                   correlation_id="cid-should-not-write")
    row_off = json.loads(list((tmp_path / "t0").glob("calls_*.jsonl"))[0]
                         .read_text(encoding="utf-8").splitlines()[0])
    assert "correlation_id" not in row_off
    assert "sanitize_enabled" not in row_off
    # _m40_trace_call 收口透传 cid 到 record
    from nucleus.llm import call_recorder as cr
    captured = {}
    class _FakeRec:
        def record(self, **kw):
            captured.update(kw)
            return "tid"
    monkeypatch.setattr(cr, "get_call_recorder", lambda: _FakeRec())
    lung = PulseLung(organ_name="肺")
    lung._log = lambda *a, **k: None
    lung._m40_trace_call(prompt="p", response="r", channel="c", model="m",
                         duration=0.1, status="success", origin="user_query",
                         correlation_id="cid-p21")
    assert captured.get("correlation_id") == "cid-p21"
    # 上游无 cid 时保持空串
    captured.clear()
    lung._m40_trace_call(prompt="p", response="r", channel="c", model="m",
                         duration=0.1, status="success", origin="user_query")
    assert captured.get("correlation_id") == ""
    # 线程局部一次性 cid -> _call_remote_api -> _call_via_channels 透传
    cap2 = {}
    lung._channels_config = lambda: {"enabled": True}
    def _fake_via(prompt, model, enable_thinking=False, **kw):
        cap2.update(kw)
        return "ok"
    lung._call_via_channels = _fake_via
    lung._m49471_set_correlation_id("cid-remote")
    assert lung._call_remote_api("q", "m1") == "ok"
    assert cap2.get("correlation_id") == "cid-remote"
    # 一次性消费：下一次无 cid
    cap2.clear()
    assert lung._call_remote_api("q", "m1") == "ok"
    assert cap2.get("correlation_id") == ""
