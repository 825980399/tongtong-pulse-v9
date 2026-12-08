# -*- coding: utf-8 -*-
"""★493.249：肝的句末回退切片 _clip_at_sentence 边界。"""
from organs.body.PulseLiver import _clip_at_sentence


def test_no_sentence_punct_hard_cut():
    s = "a" * 100
    assert _clip_at_sentence(s, 50) == "a" * 50


def test_short_sentence_and_exact_n_unchanged():
    assert _clip_at_sentence("短句。", 50) == "短句。"
    assert _clip_at_sentence("x" * 50, 50) == "x" * 50


def test_punct_within_30_hard_cut():
    s = "短。" + "x" * 100
    assert _clip_at_sentence(s, 50) == s[:50]


def test_bracket_mid_cut_backs_to_sentence():
    prefix = "这是一段足够长的前置内容用于测试回退到句末标点，确保超过三十个字符。"
    assert len(prefix) >= 30
    s = prefix + "（括号内" + "x" * 100
    out = _clip_at_sentence(s, 50)
    assert out == prefix
    assert "（" not in out


def test_none_and_empty():
    assert _clip_at_sentence(None, 50) is None
    assert _clip_at_sentence("", 50) == ""
