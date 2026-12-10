# -*- coding: utf-8 -*-
"""★493.300 刀2：对齐日志必须在 mtime 重排之后，且用重算值。"""
from __future__ import annotations

_SRC = "organs/brain/PulseCodeLearner.py"


def _src_text():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_300_alignment_log_after_reactivation():
    s = _src_text()
    _react = s.index("代码变化检测: {_reactivated_count}个已学习方法因源文件变化")
    _align = s.index("[493.299] 已理解对齐")
    assert _align > _react, "对齐日志必须在重排之后"


def test_300_alignment_uses_recomputed_pending_truth():
    s = _src_text()
    _i = s.index("[493.299] 已理解对齐")
    _seg = s[max(0, _i - 600):_i]
    assert 'progress["understood"] = sum(' in _seg
    assert "（pending 真值，重排后）" in s
