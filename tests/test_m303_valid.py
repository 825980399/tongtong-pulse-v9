# -*- coding: utf-8 -*-
"""★493.303 刀2：有效待学 = 有 doc 且未理解且未标 nodoc。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def test_303_valid_pending_excludes_understood():
    with open(_SRC, encoding="utf-8") as f:
        s = f.read()
    _i = s.index("_valid = sum(")
    _seg = s[_i:_i + 300]
    assert 'not _p.get("understood")' in _seg
    assert 'has_doc' in _seg and 'm292_nodoc' in _seg
