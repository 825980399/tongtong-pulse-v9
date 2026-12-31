# -*- coding: utf-8 -*-
"""★493.479 D5a：A127 open_url 请求级百分比分桶开关（默认 0；全部 tmp/内存，不写生产）。"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.motor.PulseController import (
    PulseController,
    _m49479_open_url_bucket,
    _m49479_open_url_percent,
    _m49479_open_url_async_decision,
)


def _wait_until(pred, timeout=3.0, step=0.02):
    _end = time.time() + timeout
    while time.time() < _end:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())


def _fake_ctl(monkeypatch, *, flag, percent=0, browser=None, fetch=None, perm=None):
    monkeypatch.setattr(config, "A127_ASYNC_OPEN_URL", flag, raising=False)
    monkeypatch.setattr(config, "A127_ASYNC_OPEN_URL_PERCENT", percent, raising=False)
    monkeypatch.setattr(config, "RUNTIME_PARAMS", {"search_cooldown_seconds": 0,
        "search_max_per_hour": 100}, raising=False)
    c = PulseController.__new__(PulseController)
    c._load_level_lock = threading.Lock()
    c._load_level = "light"
    c._last_deep_search_time = 0.0
    c._permission_config = {"operation_cooldown_seconds": 0, "max_url_opens_per_hour": 100}
    c._url_open_hour_count = 0
    c._url_open_hour_start = 0
    c._last_url_open_time = 0
    c._operation_count = 0
    c._url_open_count = 0
    c.audits = []
    c.digests = []
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._get_config = lambda k, d=True: d
    c._m49394_redact_url = lambda u: u
    c._extract_web_time = lambda content, url: 123.0
    c._is_low_quality_direction = lambda t: (False, "")
    c._select_best_search_url = lambda url, reason: url
    c._write_audit = lambda *a, **k: c.audits.append((a, k))
    c._emit_digest = lambda *a, **k: c.digests.append((a, k))
    c._check_permission = perm or (lambda *a, **k: True)
    c._m49395_outbound_allowed = lambda *a, **k: (True, "")
    c._open_browser_url = browser or (lambda url: True)
    c._fetch_url_text = fetch or (lambda url: "这是真实中文网页正文内容，用于验证抓取与摘要。")
    return c


class _SpyEx:
    def __init__(self):
        self.submitted = []

    def submit(self, key, fn, *a, **k):
        self.submitted.append(key)
        return {"status": "accepted", "dedup": False}


def _sampling_logs(c):
    return [m for m in c.logs if "[493.479 A127]" in m]


def test_m49479_defaults():
    assert config.A127_ASYNC_OPEN_URL is False
    assert config.A127_ASYNC_OPEN_URL_PERCENT == 0
    assert config.A127_ASYNC_SELECT_MODEL is False
    assert config.A127_SELECT_DEADLINE_SEC == 55
    assert config.M49397_OPEN_URL_TERMINAL_ONLY is True


def test_m49479_bucket_vectors_and_boundaries():
    # 示例向量（任务书给定，必须与实现一致）
    assert _m49479_open_url_bucket({}, "req-1") == 98
    assert _m49479_open_url_bucket({"correlation_id": "req-2"}, "https://example.com/a") == 65
    assert _m49479_open_url_bucket({}, "https://example.com/a") == 72
    # PERCENT=10：98/65/72 均不命中（bucket < percent 严格小于）
    for _p, _b in (({}, "req-1"), ({"correlation_id": "req-2"}, "https://example.com/a"),
                   ({}, "https://example.com/a")):
        _bkt = _m49479_open_url_bucket(_p, _b)
        assert _m49479_open_url_async_decision(False, 10, _p, _b) == (False, True, _bkt, 10)
    # PERCENT=99：req-1(98) 命中；req-2(65) 按 bucket<percent 公式同样命中（实测锁定）
    assert _m49479_open_url_async_decision(False, 99, {}, "req-1") == (True, True, 98, 99)
    assert _m49479_open_url_async_decision(False, 99, {"correlation_id": "req-2"}, "https://x") == (True, True, 65, 99)
    # 边界：bucket < percent（等于不命中）
    assert _m49479_open_url_async_decision(False, 98, {}, "req-1") == (False, True, 98, 98)
    assert _m49479_open_url_async_decision(False, 65, {"correlation_id": "req-2"}, "https://x") == (False, True, 65, 65)
    assert _m49479_open_url_async_decision(False, 66, {"correlation_id": "req-2"}, "https://x") == (True, True, 65, 66)
    # PERCENT=0 → 不采样不拦截（无新日志）；PERCENT=100 → 全部命中
    assert _m49479_open_url_async_decision(False, 0, {}, "req-1") == (False, False, -1, 0)
    assert _m49479_open_url_async_decision(False, 100, {}, "req-1") == (True, True, 98, 100)
    # 布尔总开关 True 优先于百分比（任意 percent 均 100% 异步、无新日志）
    for _p in (0, 10, 100, "bad", None, True, -1):
        assert _m49479_open_url_async_decision(True, _p, {}, "req-1") == (True, False, -1, 0)


def test_m49479_seed_priority_and_stability():
    # search_correlation_id 优先于 correlation_id/url
    assert _m49479_open_url_bucket(
        {"search_correlation_id": "req-1", "correlation_id": "req-2"},
        "https://example.com/a") == 98
    # 缺省依次回退
    assert _m49479_open_url_bucket(
        {"correlation_id": "req-2"}, "https://example.com/a") == 65
    assert _m49479_open_url_bucket({}, "https://example.com/a") == 72
    # 空白字符串视为空并回退；前后空白被 strip
    assert _m49479_open_url_bucket(
        {"search_correlation_id": "   ", "correlation_id": " req-2 "},
        "https://example.com/a") == 65
    assert _m49479_open_url_bucket({"search_correlation_id": "  req-1  "}, "") == 98
    # 同 seed 重复调用稳定（无随机化）
    for _ in range(100):
        assert _m49479_open_url_bucket({}, "req-1") == 98
        assert _m49479_open_url_bucket({"correlation_id": "req-2"}, "") == 65
    # 跨进程稳定（不同 PYTHONHASHSEED 下同值；证明未用内置 hash()）
    _code = ("import sys; sys.path.insert(0, r'%s'); "
             "from organs.motor.PulseController import _m49479_open_url_bucket as _f; "
             "print(_f({}, 'req-1'), _f({'correlation_id': 'req-2'}, ''))") % _ROOT
    _env = dict(os.environ)
    _env["PYTHONHASHSEED"] = "12345"
    _r = subprocess.run([sys.executable, "-c", _code], capture_output=True,
                        text=True, timeout=120, env=_env)
    assert _r.returncode == 0, _r.stderr[-500:]
    assert _r.stdout.strip().splitlines()[-1] == "98 65"


def test_m49479_distribution_2000_and_repeat_stable():
    _keys = ["m49479-key-%d" % _i for _i in range(2000)]
    _hits = sum(1 for _k in _keys
                if _m49479_open_url_bucket({"search_correlation_id": _k}, "") < 10)
    _ratio = _hits / 2000.0
    assert 0.08 <= _ratio <= 0.12, _ratio
    # 同请求重复判定结果不变
    for _k in _keys[:100]:
        _p = {"search_correlation_id": _k}
        assert (_m49479_open_url_bucket(_p, "") == _m49479_open_url_bucket(_p, ""))
        assert (_m49479_open_url_async_decision(False, 10, _p, "") ==
                _m49479_open_url_async_decision(False, 10, _p, ""))


def test_m49479_flag_false_percent0_sync_old_behavior(monkeypatch):
    import nucleus.async_ops as AO
    _spy = _SpyEx()
    monkeypatch.setattr(AO, "get_default_executor", lambda: _spy)

    def fetch(url):
        time.sleep(0.2)
        return "这是真实中文网页正文内容，用于验证开关关闭时同步抓取。"

    c = _fake_ctl(monkeypatch, flag=False, percent=0, fetch=fetch)
    t0 = time.time()
    r = c._on_open_url({"url": "https://example.com/a", "reason": "测试"})
    dt = time.time() - t0
    assert dt >= 0.2 and r["status"] == "success"
    assert len(c.digests) == 1
    assert sum(1 for a, k in c.audits if a[2] == "success") == 1
    assert _spy.submitted == []
    assert _sampling_logs(c) == []


def test_m49479_flag_true_keeps_100pct_async(monkeypatch):
    import nucleus.async_ops as AO
    for _pct in (0, 10):
        AO.reset_default_executor_for_tests()

        def browser(url):
            time.sleep(0.3)
            return True

        c = _fake_ctl(monkeypatch, flag=True, percent=_pct, browser=browser)
        try:
            t0 = time.time()
            r = c._on_open_url({"url": "https://example.com/b", "reason": "异步测试"})
            dt = time.time() - t0
            assert dt < 0.1 and r["status"] == "accepted" and r.get("async") is True
            assert _wait_until(lambda: len(c.digests) == 1 and len(c.audits) >= 1, 3.0)
            assert len(c.digests) == 1
            assert sum(1 for a, k in c.audits if a[2] == "success") == 1
            assert _sampling_logs(c) == []  # 布尔总开关 True 时不打新采样日志
            time.sleep(0.1)
            assert len(c.digests) == 1
        finally:
            AO.reset_default_executor_for_tests()


def test_m49479_flag_false_percent_hit_async_with_log(monkeypatch):
    import nucleus.async_ops as AO
    AO.reset_default_executor_for_tests()

    def browser(url):
        time.sleep(0.3)
        return True

    c = _fake_ctl(monkeypatch, flag=False, percent=99, browser=browser)
    try:
        t0 = time.time()
        r = c._on_open_url({"search_correlation_id": "req-1",
                            "correlation_id": "req-hidden-cid",
                            "url": "https://example.com/secret-page?token=abc",
                            "reason": "采样命中测试"})
        dt = time.time() - t0
        assert dt < 0.1 and r["status"] == "accepted" and r.get("async") is True
        assert _wait_until(lambda: len(c.digests) == 1 and len(c.audits) >= 1, 3.0)
        assert len(c.digests) == 1
        assert sum(1 for a, k in c.audits if a[2] == "success") == 1
        _sl = _sampling_logs(c)
        assert len(_sl) == 1, _sl
        _s = _sl[0]
        assert "bucket=98" in _s and "percent=99" in _s and "sampled=true" in _s
        for _secret in ("req-1", "req-hidden-cid", "secret-page", "token=abc", "example.com"):
            assert _secret not in _s, _s
        time.sleep(0.1)
        assert len(c.digests) == 1
    finally:
        AO.reset_default_executor_for_tests()


def test_m49479_flag_false_percent_miss_sync_with_log(monkeypatch):
    import nucleus.async_ops as AO
    _spy = _SpyEx()
    monkeypatch.setattr(AO, "get_default_executor", lambda: _spy)

    def fetch(url):
        time.sleep(0.2)
        return "这是真实中文网页正文内容，用于验证未命中走同步路径。"

    c = _fake_ctl(monkeypatch, flag=False, percent=10, fetch=fetch)
    t0 = time.time()
    r = c._on_open_url({"search_correlation_id": "req-2",
                        "url": "https://example.com/a", "reason": "未命中测试"})
    dt = time.time() - t0
    assert dt >= 0.2 and r["status"] == "success"
    assert len(c.digests) == 1
    assert sum(1 for a, k in c.audits if a[2] == "success") == 1
    assert _spy.submitted == []
    _sl = _sampling_logs(c)
    assert len(_sl) == 1 and "bucket=65" in _sl[0] and "percent=10" in _sl[0] and "sampled=false" in _sl[0]
    assert "req-2" not in _sl[0] and "example.com" not in _sl[0]


def test_m49479_invalid_percent_fail_closed_as_zero(monkeypatch):
    import nucleus.async_ops as AO
    _bad = [-1, 101, "10", True, None, 10.5]
    for _v in _bad:
        assert _m49479_open_url_percent(_v) == 0, _v
    for _v in (0, 1, 10, 100):
        assert _m49479_open_url_percent(_v) == _v
    for _v in _bad:
        _spy = _SpyEx()
        monkeypatch.setattr(AO, "get_default_executor", lambda: _spy)

        def fetch(url):
            time.sleep(0.05)
            return "非法百分比按 0 走同步旧路径的正文内容。"

        c = _fake_ctl(monkeypatch, flag=False, percent=_v, fetch=fetch)
        r = c._on_open_url({"search_correlation_id": "req-1",
                            "url": "https://example.com/a", "reason": "非法值测试"})
        assert r["status"] == "success", (_v, r)
        assert _spy.submitted == []
        assert _sampling_logs(c) == []
        assert len(c.digests) == 1


def test_m49479_prechecks_not_bypassed_and_recursion_single_submit(monkeypatch):
    import nucleus.async_ops as AO
    _spy = _SpyEx()
    monkeypatch.setattr(AO, "get_default_executor", lambda: _spy)
    # 权限拒绝：PERCENT=100 仍不提交，审计与旧行为一致
    c = _fake_ctl(monkeypatch, flag=False, percent=100, perm=lambda *a, **k: False)
    r = c._on_open_url({"url": "https://example.com/denied", "reason": "拒绝测试"})
    assert r["status"] == "blocked"
    assert sum(1 for a, k in c.audits if a[2] == "denied") == 1
    assert _spy.submitted == [] and _sampling_logs(c) == []
    # 空 URL
    c2 = _fake_ctl(monkeypatch, flag=False, percent=100)
    r2 = c2._on_open_url({"url": "", "reason": "空"})
    assert r2["status"] == "skipped" and _spy.submitted == []
    # 出站守卫拒绝
    c3 = _fake_ctl(monkeypatch, flag=False, percent=100)
    c3._m49395_outbound_allowed = lambda *a, **k: (False, "outbound_blocked")
    r3 = c3._on_open_url({"url": "https://example.com/x", "reason": "出站"})
    assert r3["status"] == "blocked"
    assert sum(1 for a, k in c3.audits if a[2] == "denied") == 1
    assert _spy.submitted == []
    # 冷却中（显式 cooldown=60 使冷却窗口生效）
    c4 = _fake_ctl(monkeypatch, flag=False, percent=100)
    monkeypatch.setattr(config, "RUNTIME_PARAMS",
                        {"search_cooldown_seconds": 60, "search_max_per_hour": 100},
                        raising=False)
    c4._last_url_open_time = time.time()
    r4 = c4._on_open_url({"url": "https://example.com/cool", "reason": "冷却"})
    assert r4["status"] == "skipped" and _spy.submitted == []
    # 递归/深度搜索路径只提交一次（终端 open_url 判定一次）
    c5 = _fake_ctl(monkeypatch, flag=False, percent=100)
    called_deep = []
    c5._search_deep = lambda *a, **k: called_deep.append(1)
    r5 = c5._on_open_url({"url": "https://www.baidu.com/s?wd=test",
                          "reason": "测试", "deep_search": True, "search_topic": "的拼音"})
    assert r5["status"] == "accepted" and called_deep == [] and len(_spy.submitted) == 1
    assert len(_sampling_logs(c5)) == 1 and "sampled=true" in _sampling_logs(c5)[0]


def test_m49479_percent_hit_queue_full_rejects(monkeypatch):
    import nucleus.async_ops as AO
    ex = AO.BoundedAsyncExecutor(max_workers=1, max_queue=1)
    gate = threading.Event()
    started = threading.Event()

    def _blk():
        started.set()
        gate.wait(3.0)

    monkeypatch.setattr(AO, "get_default_executor", lambda: ex)
    try:
        ex.submit("block", _blk)
        assert started.wait(2.0)
        assert ex.submit("filler", lambda: time.sleep(0.2))["status"] == "accepted"
        browser_called = []
        c = _fake_ctl(monkeypatch, flag=False, percent=100,
                      browser=lambda url: browser_called.append(url) or True)
        r = c._on_open_url({"url": "https://example.com/full", "reason": "队列满测试"})
        assert r["status"] == "rejected" and r["reason"] == "async_queue_full"
        assert any(k.get("detail") == "async_queue_full" for a, k in c.audits)
        assert browser_called == []  # 不回退同步、不双执行
        assert _sampling_logs(c) and "sampled=true" in _sampling_logs(c)[0]
    finally:
        gate.set()
        ex.shutdown()
        AO.reset_default_executor_for_tests()
