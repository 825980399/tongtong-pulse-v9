# -*- coding: utf-8 -*-
"""★493.311 刀4：候选收集在 return 之前，return 原样。"""
from __future__ import annotations

_SRC = "organs/brain/PulseInnerWorld.py"


def _src():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_collect_before_return_keeps_return():
    s = _src()
    _r = 'return {"status": "experience_replay", "answer": _m269_final}'
    assert s.count(_r) == 1
    _i = s.index("[311] 多路候选")
    assert s.index(_r) > _i          # 收集口在 return 之前
    _seg = s[_i:s.index(_r)]
    assert "_m269_final =" not in _seg
