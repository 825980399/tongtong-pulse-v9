# -*- coding: utf-8 -*-
"""★493.231B：strip_template_v231 / has_template_v231 专项（12 条）。"""
from nucleus.knowledge_noise_filter import has_template_v231, strip_template_v231


def test_1_fullwidth_narrow():
    v, ch, still = strip_template_v231("知识正文（由23条相关知识归纳）")
    assert v == "知识正文" and ch is True and still is False


def test_2_fullwidth_fusion():
    v, ch, still = strip_template_v231("摘要（由8条认知融合而成）")
    assert v == "摘要" and ch is True and still is False


def test_3_halfwidth():
    v, ch, still = strip_template_v231("正文(由8条相关知识归纳)")
    assert v == "正文" and ch is True and still is False


def test_4_mid_sentence_keeps_context():
    v, ch, _ = strip_template_v231("前文（由12条相关知识归纳）后文")
    assert v == "前文后文" and ch is True


def test_5_multiple_templates_loop():
    v, ch, still = strip_template_v231("A（由5条相关知识归纳）B（由6条认知融合而成）C")
    assert v == "ABC" and ch is True and still is False


def test_6_unclosed_untouched():
    src = "正文（由32条相关知识归纳..."
    v, ch, still = strip_template_v231(src)
    assert v == src and ch is False and still is True


def test_7_legal_parenthesis_untouched():
    src = "依据（由宪法规则1.3永久固定…）"
    v, ch, still = strip_template_v231(src)
    assert v == src and ch is False and still is False


def test_8_framework_note_untouched():
    src = "标注（由框架注入）"
    v, ch, still = strip_template_v231(src)
    assert v == src and ch is False and still is False


def test_9_empty_rolls_back():
    src = "（由23条相关知识归纳）"
    v, ch, still = strip_template_v231(src)
    assert v == src and ch is False and still is True


def test_10_residual_hint_rolls_back():
    src = "正文（由23条相关知识归纳）（由9条..."
    v, ch, still = strip_template_v231(src)
    assert v == src and ch is False and still is True


def test_11_trailing_ellipsis_trimmed():
    v, ch, _ = strip_template_v231("正文（由7条相关知识归纳）...")
    assert v == "正文" and ch is True


def test_12_has_template_rules():
    assert has_template_v231("（由33条相关知识归 关联3") is True
    assert has_template_v231("干净正文") is False
    assert has_template_v231("") is False
