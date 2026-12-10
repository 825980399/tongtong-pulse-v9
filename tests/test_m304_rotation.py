# -*- coding: utf-8 -*-
"""★493.304 刀1：被节流挡回的条目本轮退到队尾（活锁切断）。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def _src():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_304_rotation_uses_identity_and_pop_append():
    s = _src()
    _i = s.index("[493.304] 轮转")
    _seg = s[max(0, _i - 900):_i]
    assert "_x is current" in _seg, "必须用 is 判同一性"
    assert "_m304_q.append(_m304_q.pop(_m304_i))" in _seg, "必须 pop+append 保序"
    assert "_m304_q = list(" not in _seg and "_m304_q = sorted" not in _seg


def test_304_rotation_miss_guard():
    s = _src()
    assert "_m303_rotated_miss += 1" in s
    assert "NotFoundException" not in s


def test_304_rotation_counters_initialized_per_batch():
    s = _src()
    assert "_m303_rotated = 0" in s and "_m303_rotated_miss = 0" in s
    assert "rotated={_m303_rotated}" in s


def test_304_rotation_inside_try():
    s = _src()
    _i = s.index("_m304_q = progress.get(\"pending\")")
    _seg = s[max(0, _i - 200):_i]
    assert "try:" in _seg
