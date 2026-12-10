# -*- coding: utf-8 -*-
"""★493.304 刀2：超时剩余量单列（等式不再有歧义）。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def test_304_timeout_counter_and_log():
    with open(_SRC, encoding="utf-8") as f:
        s = f.read()
    assert "_m303_timeout = 0" in s
    assert "_m303_timeout = len(_batch) - _idx" in s
    assert "[493.304] 批次超时，剩余" in s


def test_304_timeout_included_in_equation():
    with open(_SRC, encoding="utf-8") as f:
        s = f.read()
    _i = s.index("_m303_total = (")
    _seg = s[_i:_i + 260]
    assert "+ _m303_timeout)" in _seg
    assert "timeout={_m303_timeout}" in s
