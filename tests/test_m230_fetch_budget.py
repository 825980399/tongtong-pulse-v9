# -*- coding: utf-8 -*-
"""★493.230：safe_get_with_hops 整次抓取总预算（deadline）。不发真网络。"""
import time

import pytest

import nucleus.ssrf_guard as g


class _Resp:
    def __init__(self, code, headers=None):
        self.status_code = code
        self.headers = headers or {}


class _Session:
    """假 session：按 min(每跳 sleep, timeout) 模拟请求耗时。"""

    def __init__(self, sleep_s=4.0):
        self.sleep_s = sleep_s
        self.calls = []

    def get(self, url, allow_redirects=False, timeout=None, **kwargs):
        self.calls.append((url, timeout))
        time.sleep(min(self.sleep_s, float(timeout)))
        return _Resp(302, {"Location": url + "/next"})


@pytest.fixture(autouse=True)
def _mock_net(monkeypatch):
    monkeypatch.setattr(g, "validate_outbound_url", lambda *a, **k: (True, ""))
    monkeypatch.setattr(g, "is_safe_http_url", lambda *a, **k: (True, ""))


def test_deadline_exceeded_with_three_redirects():
    s = _Session(sleep_s=4.0)
    t0 = time.monotonic()
    resp, fin, why = g.safe_get_with_hops(
        s, "http://public.example/a", timeout=8.0, deadline=10.0)
    elapsed = time.monotonic() - t0
    assert resp is None
    assert why == "deadline_exceeded"
    assert elapsed <= 11.0


def test_deadline_none_keeps_old_timeout():
    s = _Session(sleep_s=0.05)
    resp, fin, why = g.safe_get_with_hops(
        s, "http://public.example/a", timeout=0.2)
    assert resp is None
    assert why == "too_many_hops(>3)"
    assert len(s.calls) == 4
    assert all(t == 0.2 for _, t in s.calls)


def test_single_200_returns_immediately():
    class _S:
        def __init__(self):
            self.calls = 0

        def get(self, url, allow_redirects=False, timeout=None, **kwargs):
            self.calls += 1
            return _Resp(200)

    s = _S()
    t0 = time.monotonic()
    resp, fin, why = g.safe_get_with_hops(
        s, "http://public.example/a", timeout=8.0, deadline=10.0)
    elapsed = time.monotonic() - t0
    assert resp is not None and resp.status_code == 200
    assert why == ""
    assert s.calls == 1
    assert elapsed < 1.0
