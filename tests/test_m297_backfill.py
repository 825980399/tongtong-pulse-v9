# -*- coding: utf-8 -*-
"""★493.297 刀1：pending 重建回填 understood（读库对齐，不写库）。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


class _FakePool:
    def __init__(self, vals):
        self._vals = list(vals)

    def query(self, **_k):
        import types
        return [types.SimpleNamespace(value=_v) for _v in self._vals]


def test_297_backfill_marks_only_real_nodes():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    l.node_pool = _FakePool([
        "[自我理解·PulseA.foo] 功能: 真实描述。参数: a。",
        "[自我理解·PulseB.bar] 功能: (待大模型分析)。参数: b。",
    ])
    progress = {"pending": [
        {"organ": "PulseA", "method": "foo", "understood": False},
        {"organ": "PulseB", "method": "bar", "understood": False},
        {"organ": "PulseC", "method": "baz", "understood": False},
    ]}
    assert l._m297_backfill_pending_understood(progress) == 1
    assert [p["understood"] for p in progress["pending"]] == [True, False, False]
