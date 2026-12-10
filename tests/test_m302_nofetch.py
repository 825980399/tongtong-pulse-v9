# -*- coding: utf-8 -*-
"""★493.302 刀2：取不到方法体不许算「已理解」，单列为 取不到跳过。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def _src():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_302_nofetch_branch_marks_nodoc_not_understood():
    s = _src()
    _i = s.index("if not method_detail:")
    _seg = s[_i:_i + 500]
    assert 'current["m292_nodoc"] = True' in _seg
    assert "_m302_nofetch += 1" in _seg
    assert 'current["understood"] = True' not in _seg
    assert 'progress["understood"] += 1' not in _seg


def test_302_batch_log_has_two_numbers():
    s = _src()
    assert "取不到跳过={_m302_nofetch}个" in s
    assert "_m302_nofetch = 0" in s


def test_302_rescue_pop_still_present():
    s = _src()
    assert '_p.pop("m292_nodoc", None)' in s
