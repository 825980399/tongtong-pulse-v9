# -*- coding: utf-8 -*-
"""★493.301 刀2：队列按 (organ, method) 去重（保留 understood 优先）。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def _p(organ, method, understood=False, nodoc=False):
    return {"organ": organ, "method": method, "has_doc": not nodoc,
            "understood": understood, "m292_nodoc": nodoc}


def test_301_dedup_removes_duplicates():
    l = _l()
    prog = {"pending": [_p("A", "m"), _p("A", "m"), _p("B", "n")], "total_methods": 3}
    assert l._m301_dedup_pending(prog) == 1
    assert len(prog["pending"]) == 2


def test_301_dedup_keeps_understood_over_false():
    l = _l()
    prog = {"pending": [_p("A", "m"), _p("A", "m", understood=True)], "total_methods": 2}
    l._m301_dedup_pending(prog)
    assert len(prog["pending"]) == 1
    assert prog["pending"][0]["understood"] is True


def test_301_dedup_idempotent():
    l = _l()
    prog = {"pending": [_p("A", "m"), _p("A", "m")], "total_methods": 2}
    l._m301_dedup_pending(prog)
    assert l._m301_dedup_pending(prog) == 0
