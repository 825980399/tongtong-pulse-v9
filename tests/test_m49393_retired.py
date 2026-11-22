"""493.93 刀1：retired 状态全生命周期（人工下线不可被自动改写）。"""
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


@pytest.fixture()
def store(monkeypatch):
    """内存化 store：不真写盘、不读盘、persist 恒开。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M491_CHANNEL_STATE_PERSIST", True,
                        raising=False)
    from nucleus.llm import channel_state_store as _s
    _s.reset_for_tests()
    monkeypatch.setattr(_s, "_save_locked", lambda: True)
    monkeypatch.setattr(_s, "_load_locked", lambda: None)
    monkeypatch.setattr(_s, "persist_on", lambda: True)
    yield _s
    _s.reset_for_tests()


def test_m49393_retired_mark_sets_fields(store):
    _r = store.mark_retired("dead-ch", "0/21 成功")
    assert _r["state"] == "retired"
    assert _r["retired_reason"] == "0/21 成功"
    assert _r["next_revive_at"] == 0.0
    assert "retired_at" in _r


def test_m49393_retired_keeps_fail_count(store):
    """保留 fail_count / last_error（历史证据，不归零）。"""
    store._STATES["ch"] = {"state": "exhausted", "fail_count": 201,
                           "last_error": "http_error", "next_revive_at": 1.0}
    store.mark_retired("ch", "人工下线")
    assert store._STATES["ch"]["fail_count"] == 201
    assert store._STATES["ch"]["last_error"] == "http_error"


def test_m49393_mark_success_does_not_revive_retired(store):
    """★核心：`mark_success` 不得把 retired 改回 ok。"""
    store.mark_retired("ch", "x")
    store.mark_success("ch")
    assert store._STATES["ch"]["state"] == "retired"


def test_m49393_mark_http_error_does_not_override_retired(store):
    """★核心：任何 HTTP 状态都不得改写 retired（429/401/403 都试）。"""
    store.mark_retired("ch", "x")
    for _code in (429, 401, 402, 403, 500):
        store.mark_http_error("ch", _code, f"err{_code}")
        assert store._STATES["ch"]["state"] == "retired", _code


def test_m49393_retired_filtered_from_candidates(store):
    store.mark_retired("dead-ch", "x")
    store._STATES["live-ch"] = {"state": "ok", "fail_count": 0}
    _out = store.filter_candidates([{"name": "dead-ch"}, {"name": "live-ch"}])
    assert [c["name"] for c in _out] == ["live-ch"]


def test_m49393_normal_success_still_works(store):
    """非 retired 的成功路径不受影响（回归）。"""
    store._STATES["ok-ch"] = {"state": "exhausted", "fail_count": 5,
                              "next_revive_at": 9.0, "last_error": "x"}
    store.mark_success("ok-ch")
    assert store._STATES["ok-ch"]["state"] == "ok"
    assert store._STATES["ok-ch"]["fail_count"] == 0


def test_m49393_normal_http_error_still_works(store):
    """非 retired 的 429 仍走原逻辑（回归）。"""
    store._STATES["n"] = {"state": "ok", "fail_count": 0}
    store.mark_http_error("n", 429, "rate_limited")
    assert store._STATES["n"]["state"] == "rate_limited"
