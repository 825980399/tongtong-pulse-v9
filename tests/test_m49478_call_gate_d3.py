# -*- coding: utf-8 -*-
"""★493.478 D3/A200-WP2：全量计数分母 + 调用前次数闸（影子默认）+ UNPRICED/影子报表（全部 tmp）。"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution import evolution_budget as EB
from nucleus.llm import call_recorder as CR

_DELIV = os.path.join(_ROOT, "docs", "路灯与星轨对话", "交付")
_UNPRICED_MODEL = "m-gate-unpriced-test"
_CH = {"name": "test-ch", "model": _UNPRICED_MODEL,
       "api_url": "https://api.example.test/v1/chat/completions", "api_key": "k-test"}
_TGT = {"api_url": "https://api.example.test/v1/chat/completions", "api_key": "k-test",
        "model": _UNPRICED_MODEL, "source": "test-src", "channel": "test-ch"}


class _Resp:
    def __init__(self, body: bytes):
        self._b = body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _CapLogger:
    def __init__(self):
        self.rows = []

    def warning(self, msg, *args):
        self.rows.append(("WARNING", (str(msg) % args) if args else str(msg)))

    def info(self, msg, *args):
        self.rows.append(("INFO", (str(msg) % args) if args else str(msg)))

    def debug(self, msg, *args):
        self.rows.append(("DEBUG", (str(msg) % args) if args else str(msg)))


def _mk_budget(tmp_path, monkeypatch, calls=0, week_calls=0, now=None, model="m-gate"):
    now = float(now if now is not None else time.time())
    bp = str(tmp_path / "evolution_budget.json")
    os.makedirs(os.path.dirname(bp), exist_ok=True)
    day = EB._m335_day_key(now)
    wk = EB._m335_week_key(now)
    data = {
        "version": "335.1", "updated_at": now,
        "day": {"key": day, "used": 0.0, "calls": 0},
        "week": {"key": wk, "used": 0.0, "calls": int(week_calls)},
        "coverage": {
            "day_key": day, "calls": int(calls), "priced": 0, "free_zero": 0,
            "unpriced": int(calls), "no_model": 0, "no_tokens": 0,
            "table_missing": 0, "calls_unpriced": int(calls),
            "unpriced_models": ({model: int(calls)} if calls else {}),
            "calls_unpriced_ratio": (1.0 if calls else None),
            "calls_unpriced_alert": bool(calls),
            "by_model": ({model: int(calls)} if calls else {}),
        },
    }
    EB.save_budget(data, path=bp)
    monkeypatch.setattr(EB, "_m335_budget_path",
                        lambda path=None, project_root=None: (str(path) if path else bp))
    return bp, data, now


def _switches(monkeypatch, gate, shadow, day_limit=500, week_limit=2000):
    monkeypatch.setattr(config, "ENABLE_M49476_CALL_GATE", gate)
    monkeypatch.setattr(config, "ENABLE_M49476_CALL_GATE_SHADOW", shadow)
    monkeypatch.setattr(config, "M49476_CALL_GATE_DAY_LIMIT", day_limit)
    monkeypatch.setattr(config, "M49476_CALL_GATE_WEEK_LIMIT", week_limit)


def _fake_paid_trace(monkeypatch):
    import nucleus.llm.paid_api_trace as PAT
    monkeypatch.setattr(PAT, "begin", lambda *a, **k: "")
    monkeypatch.setattr(PAT, "finish", lambda *a, **k: None)


def _fake_ssrf(monkeypatch):
    import nucleus.ssrf_guard as SG
    monkeypatch.setattr(SG, "is_safe_http_url", lambda url: (True, "ok-test"))


def _bare_lung():
    from organs.body.PulseLung import PulseLung
    l = PulseLung.__new__(PulseLung)
    l._log = lambda *a, **k: None
    l._build_channel_messages = lambda p: [{"role": "user", "content": p}]
    l._apply_channel_field_policy = lambda n, kw: dict(kw)
    l._apply_ark_seed_complexity_routing = lambda n, kw, p: kw
    l._resolve_channel_timeout = lambda ch, cfg: 1.0
    l._channel_http_dump_enabled = lambda: False
    l._mask_headers = lambda h: {}
    l._m32_record_quota_usage = lambda n, d: None
    l._m363_note_quality_signal = lambda *a, **k: None
    l._m360_extract_truncated = lambda d: False
    return l


def test_d3b_matrix_and_counts(tmp_path, monkeypatch):
    bp, _d, now = _mk_budget(tmp_path, monkeypatch, calls=500)
    # 出厂默认：总闸 False + SHADOW True → 不拦、超阈只记 would_block
    _switches(monkeypatch, False, True)
    r = EB.check_call_gate(model="m-gate", now=now)
    assert r["allowed"] is True and r["would_block"] is True and r["shadow"] is True
    assert r["reason"].startswith("would_block:") and "day_limit" in r["reason"]
    st = EB.call_gate_stats(path=bp)
    assert st["would_block"] == 1 and st["blocked_calls"] == 0
    # 总闸开 + shadow 关（仅测试 monkeypatch）：拦截 + blocked_calls 单列 + gate_blocked trace
    cap = _CapLogger()
    monkeypatch.setattr(EB, "_module_logger", cap)
    _switches(monkeypatch, True, False)
    r2 = EB.check_call_gate(model="m-gate-block", now=now)
    assert r2["allowed"] is False and r2["would_block"] is True
    assert r2["reason"] == "blocked:day_limit"
    st2 = EB.call_gate_stats(path=bp)
    assert st2["blocked_calls"] == 1 and st2["would_block"] == 1
    assert any("gate_blocked" in m for _lv, m in cap.rows), cap.rows
    # 被拦调用不计入 coverage.calls
    cov = EB.load_budget(path=bp)["coverage"]
    assert cov["calls"] == 500 and cov["unpriced"] == 500
    # 总闸开 + shadow 开：影子优先不拦，只记 would_block
    _switches(monkeypatch, True, True)
    r3 = EB.check_call_gate(model="m-gate", now=now)
    assert r3["allowed"] is True and r3["would_block"] is True and r3["shadow"] is True
    st3 = EB.call_gate_stats(path=bp)
    assert st3["would_block"] == 2 and st3["blocked_calls"] == 1
    # 双关：disabled 零记账零写盘（账本字节不变）
    _switches(monkeypatch, False, False)
    before = open(bp, "rb").read()
    r4 = EB.check_call_gate(model="m-gate", now=now)
    assert r4 == {"allowed": True, "reason": "disabled", "would_block": False,
                  "shadow": False, "gate_error": False}
    assert open(bp, "rb").read() == before
    # 周阈值触发（day calls 0 / week 2000）
    bp2, _d2, now2 = _mk_budget(tmp_path / "w", monkeypatch, calls=0, week_calls=2000)
    _switches(monkeypatch, True, False)
    r5 = EB.check_call_gate(model="m-gate", now=now2)
    assert r5["allowed"] is False and r5["would_block"] is True
    assert r5["reason"] == "blocked:week_limit"
    # 未超阈：allowed / 无 would_block / reason ok
    bp3, _d3, now3 = _mk_budget(tmp_path / "u", monkeypatch, calls=1, week_calls=1)
    _switches(monkeypatch, True, False)
    r6 = EB.check_call_gate(model="m-gate", now=now3)
    assert r6["allowed"] is True and r6["would_block"] is False and r6["reason"] == "ok"


def test_d3b_gate_error_fail_open(tmp_path, monkeypatch):
    bp, _d, now = _mk_budget(tmp_path, monkeypatch, calls=0)
    _switches(monkeypatch, True, False)
    before_mem = int(EB._M49478_GATE_ERROR_MEM.get("n") or 0)

    def _boom(*a, **k):
        raise RuntimeError("boom_gate")

    monkeypatch.setattr(EB, "_m49478_day_limit", _boom)
    r = EB.check_call_gate(model="m-fail", path=bp, now=now)
    assert r["allowed"] is True and r["reason"] == "gate_error" and r["gate_error"] is True
    assert int(EB._M49478_GATE_ERROR_MEM.get("n") or 0) == before_mem + 1
    st = EB.call_gate_stats(path=bp)
    assert st["gate_errors"] >= 1


def test_d3a_full_denominator_concurrency_timeout_rollover(tmp_path, monkeypatch):
    bp = str(tmp_path / "evolution_budget.json")
    os.makedirs(os.path.dirname(bp), exist_ok=True)
    _switches(monkeypatch, False, True)
    ts = time.time()
    # 六分项各 1：算术不变量 coverage.calls == 分项和
    for basis, model in (("priced", "deepseek-v4-flash"), ("free_zero", "glm-4-flash"),
                         ("unpriced", _UNPRICED_MODEL), ("no_tokens", "deepseek-v4-flash"),
                         ("no_model", ""), ("table_missing", "deepseek-v4-flash")):
        EB.record_cost(0.0011 if basis == "priced" else None, ts, path=bp,
                       model=model, basis=basis, origin="system_internal")
    cov = EB.load_budget(path=bp)["coverage"]
    assert cov["calls"] == 6
    parts = sum(int(cov.get(k) or 0) for k in
                ("priced", "free_zero", "unpriced", "no_tokens", "no_model", "table_missing"))
    assert parts == cov["calls"]
    assert cov["calls_unpriced"] == 2  # free_zero + unpriced
    assert sum(cov["by_model"].values()) == 6
    # 并发 record_cost：双线程各 5 次 → 计数恰好 +10
    def _worker():
        for _i in range(5):
            EB.record_cost(0.001, ts, path=bp, model="deepseek-v4-flash",
                           basis="priced", origin="evolution_task")

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    cov2 = EB.load_budget(path=bp)["coverage"]
    assert cov2["calls"] == 16
    # 锁超时：ok=False，计数不增
    import nucleus.data.atomic_io as _aio
    orig_lf = _aio.lock_for

    def _lt(*a, **k):
        raise _aio.LockTimeoutError("test", 1)

    monkeypatch.setattr(_aio, "lock_for", _lt)
    r = EB.record_cost(0.001, ts, path=bp, model="deepseek-v4-flash",
                       basis="priced", origin="evolution_task")
    assert r["ok"] is False and r["reason"] == "lock_timeout"
    monkeypatch.setattr(_aio, "lock_for", orig_lf)
    cov3 = EB.load_budget(path=bp)["coverage"]
    assert cov3["calls"] == 16
    # 跨日/跨周 rollover（周日 23:00 → 周一 01:00）
    t_sun = time.mktime((2026, 12, 27, 23, 0, 0, 0, 0, -1))
    t_mon = time.mktime((2026, 12, 28, 1, 0, 0, 0, 0, -1))
    bp2 = str(tmp_path / "roll.json")
    EB.record_cost(0.002, t_sun, path=bp2, model="deepseek-v4-flash", basis="priced",
                   origin="user_query")
    d1 = EB.load_budget(path=bp2)
    EB.record_cost(0.002, t_mon, path=bp2, model="deepseek-v4-flash", basis="priced",
                   origin="user_query")
    d2 = EB.load_budget(path=bp2)
    assert d2["day"]["key"] == "20261228" and d2["day"]["calls"] == 1
    assert d2["day"]["key"] != d1["day"]["key"]
    assert d2["week"]["key"] != d1["week"]["key"]
    assert d2["coverage"]["day_key"] == "20261228" and d2["coverage"]["calls"] == 1


def test_d3b_channel_client_gate_block_and_recorder(tmp_path, monkeypatch):
    from nucleus.reasoning import channel_client as CC
    _fake_paid_trace(monkeypatch)
    _fake_ssrf(monkeypatch)
    calls = []
    body = json.dumps({"model": _UNPRICED_MODEL,
                       "choices": [{"message": {"content": "ok-channel"}}],
                       "usage": {"prompt_tokens": 2, "completion_tokens": 3,
                                 "total_tokens": 5}}).encode("utf-8")

    def _fake_urlopen(req, timeout=None):
        calls.append(req)
        return _Resp(body)

    monkeypatch.setattr(CC.urllib.request, "urlopen", _fake_urlopen)
    # 拦截：总闸开 + shadow 关 + 超阈 → urlopen 未发起、blocked_calls+1、coverage.calls 不增
    bp, _d, _now = _mk_budget(tmp_path, monkeypatch, calls=500)
    _switches(monkeypatch, True, False)
    rec = CR.LLMCallRecorder(base_dir=str(tmp_path / "traces"))
    monkeypatch.setattr(CR, "get_call_recorder", lambda: rec)
    out = CC.call_channel(_CH, "hi", timeout=1)
    assert out["ok"] is False and "call_gate_blocked" in str(out["error"])
    assert len(calls) == 0
    st = EB.call_gate_stats(path=bp)
    assert st["blocked_calls"] == 1
    assert EB.load_budget(path=bp)["coverage"]["calls"] == 500
    assert rec._written == 0
    # allow：未超阈 → 请求发起并经 recorder 接入 coverage.calls 全量分母（+1）
    bp2, _d2, _n2 = _mk_budget(tmp_path / "allow", monkeypatch, calls=0)
    out2 = CC.call_channel(_CH, "hi", timeout=1)
    assert out2["ok"] is True and out2["text"] == "ok-channel"
    assert len(calls) == 1
    cov = EB.load_budget(path=bp2)["coverage"]
    assert cov["calls"] == 1 and cov["unpriced"] == 1
    assert rec._written >= 1


def test_d3b_pulselung_channel_gate_block_and_allow(tmp_path, monkeypatch):
    import nucleus.field.InfoField as IF
    import nucleus.ssrf_guard as SG
    _fake_paid_trace(monkeypatch)
    monkeypatch.setattr(SG, "is_safe_http_url", lambda url: (True, "ok-test"))
    monkeypatch.setattr(IF, "get_info_field", lambda *a, **k: None)
    opened = []
    body = json.dumps({"choices": [{"message": {"content": "ok-lung"}}],
                       "usage": {"total_tokens": 3}}).encode("utf-8")

    def _fake_open(req, timeout=None):
        opened.append(req)
        return _Resp(body)

    monkeypatch.setattr(SG, "m49470_strict_urlopen", _fake_open)
    bp, _d, _now = _mk_budget(tmp_path, monkeypatch, calls=500)
    _switches(monkeypatch, True, False)
    l = _bare_lung()
    assert l._call_channel(dict(_CH), "hi") is None
    assert len(opened) == 0
    assert EB.call_gate_stats(path=bp)["blocked_calls"] == 1
    bp2, _d2, _n2 = _mk_budget(tmp_path / "allow", monkeypatch, calls=0)
    l2 = _bare_lung()
    assert l2._call_channel(dict(_CH), "hi") == "ok-lung"
    assert len(opened) == 1


def test_d3b_pulselung_remote_gate_block_and_allow(tmp_path, monkeypatch):
    import nucleus.api_rate_limiter as ARL
    import nucleus.ssrf_guard as SG
    _fake_paid_trace(monkeypatch)
    monkeypatch.setattr(ARL, "get_api_limiter",
                        lambda: SimpleNamespace(acquire=lambda timeout=30: True,
                                                release=lambda: None))
    monkeypatch.setattr(SG, "is_safe_http_url", lambda url: (True, "ok-test"))
    opened = []
    body = json.dumps({"choices": [{"message": {"content": "ok-remote"}}],
                       "usage": {"total_tokens": 4}}).encode("utf-8")

    def _fake_open(req, timeout=None):
        opened.append(req)
        return _Resp(body)

    monkeypatch.setattr(SG, "m49470_strict_urlopen", _fake_open)
    monkeypatch.setattr(config, "REMOTE_API_CONFIG",
                        {"api_url": "https://api.example.test/v1/chat/completions",
                         "api_key": "k-test"})
    l = _bare_lung()
    l._channels_config = lambda: None
    l._m457_time_prefix = lambda: ""
    l._m28_max_tokens_nonchannel = lambda: 16
    l._record_model_result = lambda *a, **k: None
    bp, _d, _now = _mk_budget(tmp_path, monkeypatch, calls=500)
    _switches(monkeypatch, True, False)
    assert l._call_remote_api("hi", model=_UNPRICED_MODEL) is None
    assert len(opened) == 0
    assert EB.call_gate_stats(path=bp)["blocked_calls"] == 1
    bp2, _d2, _n2 = _mk_budget(tmp_path / "allow", monkeypatch, calls=0)
    assert l._call_remote_api("hi", model=_UNPRICED_MODEL) == "ok-remote"
    assert len(opened) == 1


def _engine_mocks(monkeypatch, tmp_path):
    import nucleus.api_rate_limiter as ARL
    import nucleus.ssrf_guard as SG
    http_calls = []
    body = {"model": _UNPRICED_MODEL,
            "choices": [{"message": {"content": "ok-engine"}}],
            "usage": {"total_tokens": 6}}

    def _fake_safe(*a, **k):
        http_calls.append(1)
        return True, dict(body)

    monkeypatch.setattr(SG, "safe_http_json", _fake_safe)
    monkeypatch.setattr(ARL, "api_rate_limited", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr(ARL, "get_llm_call_config",
                        lambda: {"timeout_by_purpose": {"general": 1.0},
                                 "enable_rate_limit": False})
    monkeypatch.setattr(ARL, "account_key_for", lambda k, u: "test-account")
    monkeypatch.setattr(config, "get_llm_call_targets", lambda model=None: [dict(_TGT)])
    rec = CR.LLMCallRecorder(base_dir=str(tmp_path / "traces"))
    monkeypatch.setattr(CR, "get_call_recorder", lambda: rec)
    return http_calls, rec


def test_d3b_evolution_engine_gate_block_and_allow(tmp_path, monkeypatch):
    from nucleus.evolution.LLMEvolutionEngine import LLMEvolutionEngine
    http_calls, rec = _engine_mocks(monkeypatch, tmp_path)
    engine = LLMEvolutionEngine(project_root=_ROOT)
    engine._log = lambda *a, **k: None
    bp, _d, _now = _mk_budget(tmp_path, monkeypatch, calls=500)
    _switches(monkeypatch, True, False)
    assert engine._call_llm("sys", "prompt") is None
    assert len(http_calls) == 0
    assert "call_gate_blocked" in str(getattr(engine, "_m44_last_error", ""))
    assert EB.call_gate_stats(path=bp)["blocked_calls"] == 1
    assert EB.load_budget(path=bp)["coverage"]["calls"] == 500
    assert rec._written == 0
    bp2, _d2, _n2 = _mk_budget(tmp_path / "allow", monkeypatch, calls=0)
    engine2 = LLMEvolutionEngine(project_root=_ROOT)
    engine2._log = lambda *a, **k: None
    assert engine2._call_llm("sys", "prompt") == "ok-engine"
    assert len(http_calls) == 1
    assert EB.load_budget(path=bp2)["coverage"]["calls"] == 1
    assert rec._written >= 1


def test_d3b_reflection_engine_gate_block_and_allow(tmp_path, monkeypatch):
    from nucleus.evolution.SelfReflectionEngine import SelfReflectionEngine
    http_calls, rec = _engine_mocks(monkeypatch, tmp_path)
    engine = SelfReflectionEngine(project_root=_ROOT)
    bp, _d, _now = _mk_budget(tmp_path, monkeypatch, calls=500)
    _switches(monkeypatch, True, False)
    assert engine._call_llm("sys", "prompt") is None
    assert len(http_calls) == 0
    assert "call_gate_blocked" in str(getattr(engine, "_m44_last_error", ""))
    assert EB.call_gate_stats(path=bp)["blocked_calls"] == 1
    assert EB.load_budget(path=bp)["coverage"]["calls"] == 500
    assert rec._written == 0
    bp2, _d2, _n2 = _mk_budget(tmp_path / "allow", monkeypatch, calls=0)
    engine2 = SelfReflectionEngine(project_root=_ROOT)
    assert engine2._call_llm("sys", "prompt") == "ok-engine"
    assert len(http_calls) == 1
    assert EB.load_budget(path=bp2)["coverage"]["calls"] == 1


def test_d3b_default_shadow_no_block_and_shadow_report(tmp_path, monkeypatch):
    from nucleus.reasoning import channel_client as CC
    _fake_paid_trace(monkeypatch)
    _fake_ssrf(monkeypatch)
    calls = []
    body = json.dumps({"choices": [{"message": {"content": "ok-shadow"}}],
                       "usage": {"total_tokens": 2}}).encode("utf-8")

    def _fake_urlopen(req, timeout=None):
        calls.append(req)
        return _Resp(body)

    monkeypatch.setattr(CC.urllib.request, "urlopen", _fake_urlopen)
    bp, _d, now = _mk_budget(tmp_path, monkeypatch, calls=500)
    _switches(monkeypatch, False, True)  # 出厂默认：总闸关 + 影子开
    rec = CR.LLMCallRecorder(base_dir=str(tmp_path / "traces"))
    monkeypatch.setattr(CR, "get_call_recorder", lambda: rec)
    out = CC.call_channel(_CH, "hi", timeout=1)
    assert out["ok"] is True and len(calls) == 1  # 影子不拦、主链结果不变
    st = EB.call_gate_stats(path=bp)
    assert st["would_block"] == 1 and st["blocked_calls"] == 0
    # 报表生成（每日结算函数）：字段齐全、与预算对账
    day = EB._m335_day_key(now)
    out_path = EB.write_call_gate_shadow_report(day, path=bp, now=now)
    assert out_path and os.path.isfile(out_path)
    rep = json.load(open(out_path, encoding="utf-8"))
    for k in ("schema_version", "day", "interval", "coverage_calls", "priced", "unpriced",
              "no_model", "would_block", "by_model", "day_used", "day_limit",
              "unpriced_ratio", "p95_daily_calls", "shadow_mode"):
        assert k in rep, k
    assert rep["schema_version"] == "evolution_call_gate_shadow_v1"
    assert rep["day"] == day and rep["shadow_mode"] is True
    assert rep["would_block"] == 1 and rep["blocked_calls"] == 0
    cov = EB.load_budget(path=bp)["coverage"]
    assert rep["coverage_calls"] == cov["calls"] == 501  # 既有 500 + 本次真实调用 record_cost +1
    assert rep["priced"] == cov["priced"] and rep["unpriced"] == cov["unpriced"]
    assert rep["unpriced_ratio"] == cov["calls_unpriced_ratio"]
    assert rep["day_used"] is not None
    assert any(m["model"] == _UNPRICED_MODEL for m in rep["by_model"])
    # 同日幂等覆盖：再写一次（修改账本 would_block）→ 文件更新，无 tmp 残留
    data = EB.load_budget(path=bp)
    data["call_gate"]["would_block"] = 7
    data["call_gate"]["days"][day]["would_block"] = 7
    EB.save_budget(data, path=bp)
    out_path2 = EB.write_call_gate_shadow_report(day, path=bp, now=now)
    assert out_path2 == out_path
    rep2 = json.load(open(out_path, encoding="utf-8"))
    assert rep2["would_block"] == 7
    assert not [x for x in os.listdir(os.path.dirname(out_path)) if ".tmp" in x]


def test_d3c_price_schema_unpriced_ratio_and_report_atomic(tmp_path, monkeypatch):
    p1 = os.path.join(_DELIV, "493.478_price_table_schema_sample.json")
    p2 = os.path.join(_DELIV, "493.478_call_gate_shadow_schema_sample.json")
    s1 = json.load(open(p1, encoding="utf-8"))
    assert set(("model", "price_per_1k", "state", "confidence", "source")) <= set(s1["fields"])
    for smp in s1["samples"]:
        assert set(("model", "price_per_1k", "state", "confidence", "source")) <= set(smp)
        assert smp["state"] in ("priced", "free_zero", "unpriced")
        assert smp["confidence"] in ("high", "low", "unknown")
    glm = [x for x in s1["samples"] if x["model"] == "glm-4.7-flash"][0]
    assert glm["state"] == "unpriced" and glm["price_per_1k"] is None
    s2 = json.load(open(p2, encoding="utf-8"))
    for k in ("day", "interval", "coverage_calls", "priced", "unpriced", "no_model",
              "would_block", "by_model", "day_used", "day_limit", "unpriced_ratio",
              "p95_daily_calls", "shadow_mode"):
        assert k in s2, k
    # 未定价：glm-4.7-flash 计入 unpriced_models/unpriced_ratio，不猜价
    bp = str(tmp_path / "evolution_budget.json")
    os.makedirs(os.path.dirname(bp), exist_ok=True)
    _switches(monkeypatch, False, True)
    ts = time.time()
    EB.record_cost(0.002, ts, path=bp, model="deepseek-v4-flash", basis="priced",
                   origin="system_internal")
    for _ in range(4):
        EB.record_cost(None, ts, path=bp, model="glm-4.7-flash", basis="unpriced",
                       origin="system_internal")
    st = EB.budget_state(now=ts, path=bp)
    assert st["calls_all"] == 5 and st["calls_unpriced"] == 4
    assert st["unpriced_models"]["glm-4.7-flash"] == 4
    assert st["calls_unpriced_ratio"] == round(4 / 5, 4)
    assert st["calls_unpriced_alert"] is False
    assert CR._compute_cost_estimate("glm-4.7-flash", 1000) is None
    assert CR._m340_price_of("glm-4.7-flash") is None
    # 报表原子写失败：返回 None、旧文件保留、无半文件
    day = EB._m335_day_key(ts)
    out = EB.write_call_gate_shadow_report(day, path=bp, now=ts)
    assert out and os.path.isfile(out)
    old_bytes = open(out, "rb").read()
    import nucleus.data.atomic_io as _aio
    orig_awj = _aio.atomic_write_json
    monkeypatch.setattr(_aio, "atomic_write_json",
                        lambda *a, **k: SimpleNamespace(ok=False, error="disk full"))
    assert EB.write_call_gate_shadow_report(day, path=bp, now=ts) is None
    assert open(out, "rb").read() == old_bytes
    monkeypatch.setattr(_aio, "atomic_write_json", orig_awj)
    # p95：满 7 天才有值，不足 7 天 null（不伪造）
    data = EB.load_budget(path=bp)
    data["call_gate"] = {
        "schema": "evolution_call_gate_state_v1", "day_key": day,
        "would_block": 0, "blocked_calls": 0, "gate_errors": 0,
        "days": {f"2026120{i}": {"calls": i * 10, "would_block": 0, "blocked_calls": 0}
                 for i in range(1, 8)},
    }
    EB.save_budget(data, path=bp)
    rep7 = EB.build_call_gate_shadow_report("20261207", path=bp, now=ts)
    assert rep7["p95_daily_calls"] == 70
    data["call_gate"]["days"].pop("20261201")
    EB.save_budget(data, path=bp)
    rep6 = EB.build_call_gate_shadow_report("20261207", path=bp, now=ts)
    assert rep6["p95_daily_calls"] is None


def test_d3a_tools_excluded_and_switch_off_verbatim(tmp_path, monkeypatch):
    buckets = EB.tool_exit_buckets()
    paths = [b["path"] for b in buckets]
    assert any("live_gold9_148" in p for p in paths)
    assert any("m49333_" in p for p in paths)
    assert any("m49379" in p for p in paths) and any("m49380" in p for p in paths)
    assert any("probe_free_channels" in p for p in paths)
    assert all(b["counted_in_coverage"] is False for b in buckets)
    src_gold = open(os.path.join(_ROOT, "tools", "ci", "live_gold9_148.py"),
                    encoding="utf-8").read()
    assert "check_call_gate" not in src_gold
    # 双关（False/False）：旧行为逐字（账本无 call_gate / by_model 新字段；check 零写盘）
    bp = str(tmp_path / "off.json")
    os.makedirs(os.path.dirname(bp), exist_ok=True)
    _switches(monkeypatch, False, False)
    now = time.time()
    EB.record_cost(0.002, now, path=bp, model="deepseek-v4-flash", basis="priced",
                   origin="user_query")
    d = EB.load_budget(path=bp)
    assert "call_gate" not in d
    assert "by_model" not in (d.get("coverage") or {})
    before = open(bp, "rb").read()
    r = EB.check_call_gate(model="deepseek-v4-flash", path=bp, now=now)
    assert r["allowed"] is True and r["reason"] == "disabled" and r["would_block"] is False
    assert open(bp, "rb").read() == before
    # 影子开（默认）：同 record_cost 账本含 by_model / call_gate
    bp2 = str(tmp_path / "on.json")
    _switches(monkeypatch, False, True)
    EB.record_cost(0.002, now, path=bp2, model="deepseek-v4-flash", basis="priced",
                   origin="user_query")
    d2 = EB.load_budget(path=bp2)
    assert d2["coverage"]["by_model"].get("deepseek-v4-flash") == 1
    assert "call_gate" in d2 and "days" in d2["call_gate"]
    # pytest 下默认生产路径的影子报表写盘被守卫（不写生产 data/）
    guard_day = "20991231"
    assert EB.write_call_gate_shadow_report(guard_day) is None
    assert not os.path.exists(os.path.join(_ROOT, "data", "evolution",
                                           f"call_gate_shadow_{guard_day}.json"))
