# -*- coding: utf-8 -*-
"""★493.304 刀3：异常出口不得置 understood（第三个假理解源）。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def test_304_exception_does_not_mark_understood():
    with open(_SRC, encoding="utf-8") as f:
        s = f.read()
    _i = s.index("获取方法详情失败({organ_name}.{method_name})")
    _seg = s[_i:_i + 900]
    assert 'current["m292_nodoc"] = True' in _seg
    assert 'current["understood"] = True' not in _seg
    assert 'progress["understood"] += 1' not in _seg
    assert "_m303_exception += 1" in _seg
