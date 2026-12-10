# -*- coding: utf-8 -*-
"""★493.303 刀1：六结局全计数（等式/同源/日志级别）+ 刀2 有效待学口径。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def _src():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_303_six_counters_present():
    s = _src()
    for _k in ("_m303_exception", "_m303_throttle", "_m303_nodoc",
               "_m303_already", "_m303_created"):
        assert f"{_k} = 0" in s and f"{_k} += 1" in s
    # nofetch 与 _m302_nofetch 同源：不许另建 _m303_nofetch
    assert "_m303_nofetch" not in s
    assert "_m302_nofetch += 1" in s


def test_303_outcome_debug_lines_and_summary():
    s = _src()
    for _label in ("= exception", "= nofetch", "= throttle",
                   "= nodoc", "= already", "= created"):
        assert f"[493.303] 结局 {{organ_name}}.{{method_name}} {_label}" in s
    assert "[493.303] 结局汇总:" in s
    assert "等式={_m303_eq}" in s
    assert "口差={_m303_gap}" in s


def test_303_outcome_logs_are_debug():
    s = _src()
    _i = s.index('f"[493.303] 结局 {organ_name}')
    _seg = s[max(0, _i - 200):_i]
    assert "LogLevel.DEBUG" in _seg
    _j = s.index('f"[493.303] 结局汇总:')
    _seg2 = s[max(0, _j - 120):_j]
    assert "LogLevel.INFO" in _seg2
