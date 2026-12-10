# -*- coding: utf-8 -*-
"""★493.297 刀5：[/internal] 闭标签必须与开标签一起剥掉，且不吞正文。"""
from __future__ import annotations

from organs.brain.PulseInnerWorld import PulseInnerWorld


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    return iw


def test_closing_tag_removed_with_open():
    out = _iw()._sanitize_answer("[internal] code [/internal] 答复")
    assert "[internal]" not in out and "[/internal]" not in out
    assert "答复" in out


def test_closing_tag_only_removed_without_eating_text():
    out = _iw()._sanitize_answer("正常答复[/internal]")
    assert out == "正常答复"


def test_normal_answer_untouched():
    assert _iw()._sanitize_answer("1+1=2") == "1+1=2"
