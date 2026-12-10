# -*- coding: utf-8 -*-
"""★493.298 刀3：understood 两口径合一（progress = pending 真值；get_stats 同源）。"""
from __future__ import annotations

import types

from organs.brain.PulseCodeLearner import PulseCodeLearner


class _FakePool:
    def __init__(self, vals):
        self._vals = list(vals)

    def query(self, **_k):
        return [types.SimpleNamespace(value=_v) for _v in self._vals]


def _learner(vals):
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    l.node_pool = _FakePool(vals)
    l._code_call_graph = {}
    l.organ_name = "PulseCodeLearner"
    l._heartbeat_count = 0
    l.is_running = False
    return l


def test_298_backfill_syncs_progress_count():
    l = _learner(["[自我理解·PulseA.foo] 功能: 真。参数: a。"])
    progress = {"understood": 9999, "pending": [
        {"organ": "PulseA", "method": "foo", "understood": False},
        {"organ": "PulseB", "method": "bar", "understood": False},
    ]}
    l._m297_backfill_pending_understood(progress)
    assert progress["understood"] == 1


def test_298_get_stats_equals_progress():
    l = _learner(["[自我理解·PulseA.foo] 功能: 真。参数: a。"])
    progress = {"understood": 0, "total_methods": 2, "pending": [
        {"organ": "PulseA", "method": "foo", "understood": False},
        {"organ": "PulseB", "method": "bar", "understood": False},
    ]}
    l._code_understanding_progress = progress
    l._m297_backfill_pending_understood(progress)
    st = l.get_stats()
    assert st["understood"] == progress["understood"] == 1
