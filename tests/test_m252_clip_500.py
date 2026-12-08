# -*- coding: utf-8 -*-
"""★493.252：500 字截断点句末回退。"""
from organs.body.PulseLiver import _clip_at_sentence


def test_no_punct_500_hard_cut():
    s = "a" * 600
    assert _clip_at_sentence(s, 500) == s[:500]


def test_exact_500_unchanged():
    s = "x" * 500
    assert _clip_at_sentence(s, 500) == s


def test_short_sentence_unchanged():
    assert _clip_at_sentence("短句。", 500) == "短句。"
