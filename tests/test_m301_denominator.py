# -*- coding: utf-8 -*-
"""★493.301 刀1：total_methods 唯一写点 = len(pending)（去重/瘦身后）。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner

_SRC = "organs/brain/PulseCodeLearner.py"


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def test_301_total_equals_pending_len():
    l = _l()
    prog = {"pending": [{"organ": "A", "method": "a"}, {"organ": "B", "method": "b"}],
            "total_methods": 8951}
    assert l._m301_finalize_total(prog) == 2
    assert prog["total_methods"] == len(prog["pending"]) == 2


def test_301_total_single_write_point():
    """补差里不许再写 total_methods（唯一写点在 _m301_finalize_total）。"""
    with open(_SRC, encoding="utf-8") as f:
        s = f.read()
    _i = s.index("def _m300_ensure_organ_coverage")
    _j = s.index("def _m301_dedup_pending")
    _seg = s[_i:_j]
    assert 'progress["total_methods"] =' not in _seg
    assert 'progress["total_methods"] = _n' in s
