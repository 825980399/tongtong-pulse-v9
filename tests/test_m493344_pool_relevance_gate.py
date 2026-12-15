# -*- coding: utf-8 -*-
import pytest
import config as _cfg349


@pytest.fixture(autouse=True)
def _nodry349(monkeypatch):
    monkeypatch.setattr(_cfg349, "CONVERSATION_POOL_DRY_RUN", False)


import threading
from nucleus.observation import output_quality as q
from organs.brain.pulse_inner_world_support import (
    _m344_local_relevance, _m344_should_pool)


def setup_function():
    q.clear()


def test_record_latest_and_cap():
    for i in range(70):
        q.record(f"c{i}", 0.1)
    assert q.latest()[0] == 0.1
    assert q.get("c0") is None and q.get("c69") == 0.1


def test_thread_safe():
    def w(n):
        for i in range(50):
            q.record(f"t{n}-{i}", 0.5)
    ts = [threading.Thread(target=w, args=(i,)) for i in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert q.latest()[0] == 0.5


def test_high_pool_and_low_block():
    assert _m344_should_pool("答" * 20, 10, 0.9, 0.5, 0.8, 0.6) is True
    assert _m344_should_pool("答" * 20, 10, 0.9, 0.5, 0.49, 0.6) is False


def test_boundary_06_pools():
    assert _m344_should_pool("答" * 20, 10, 0.9, 0.5, 0.6, 0.6) is True


def test_none_rel_not_blocked():
    assert _m344_should_pool("答" * 20, 10, 0.9, 0.5, None, 0.6) is True


def test_local_relevance_good_vs_bad():
    assert _m344_local_relevance("你的胃是怎么消化的", "胃负责消化，通过胃酸分解食物。") >= 0.6
    assert _m344_local_relevance("曈曈今天状态怎么样", "今天天气不错。") < 0.6


def test_shared_source_used():
    q.record("cid", 0.49, "low")
    assert q.latest() == (0.49, "cid")
