# -*- coding: utf-8 -*-
"""★493.229：新建 L2/L3 v2 真化 + 回退去模板 + 剥离判定口径。"""
import types

import config
from nucleus.knowledge_noise_filter import strip_template_v228
from nucleus.mnemosyne.PulseNode import PulseNode
from organs.body.PulseLiver import PulseLiver


def _pl(summary):
    pl = PulseLiver.__new__(PulseLiver)
    pl.organ_name = "肝"
    pl._log = lambda *a, **k: None
    pl._m229a_total = 0
    pl._m229a_v2 = 0
    pl._m229a_skip = 0
    pl._m229a_logged = 0
    pl._m226_l2_count = 0
    pl._collect_group_features = lambda nodes: {
        "all_keywords": ["k1", "k2"], "all_values": ["v"], "total_abstraction": 0.6,
        "quality_nodes": list(nodes)}
    pl._build_l2_summary = lambda *a, **k: summary
    return pl


def _ctx(pl, n=3):
    nodes = [PulseNode(value="v%d" % i, keywords=["k1"], evol_level="L1",
                       source_organ="t229") for i in range(n)]
    return pl._build_compress_context("/p/q", nodes)


def test_1_l2_embedded_fullwidth():
    c = _ctx(_pl("正文中段（由8条相关知识归纳）后续"))
    n = c["l2_node"]
    assert "（由8条" not in n.value
    assert n.template_version == "v2"


def test_2_l2_embedded_halfwidth():
    c = _ctx(_pl("正文(由8条相关知识归纳)后续"))
    n = c["l2_node"]
    assert "(由8条" not in n.value
    assert n.template_version == "v2"


def test_3_l2_hint_only_no_v2():
    c = _ctx(_pl("正文（由若干条相关知识归纳）"))
    n = c["l2_node"]
    assert n.template_version == ""


def test_4_l2_clean_gets_v2_and_count():
    c = _ctx(_pl("完全干净的摘要"), 4)
    n = c["l2_node"]
    assert n.value == "完全干净的摘要"
    assert n.template_version == "v2"
    assert n.source_count == 4


def test_5_strip_whitespace_only_no_did():
    v, did = strip_template_v228("  正文  ")
    assert v == "正文" and did is False


def test_6_fallback_stripped(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_LIVER_SEMANTIC_SUMMARY", False)
    pl = PulseLiver.__new__(PulseLiver)
    pl._log = lambda *a, **k: None
    out = pl._build_l2_summary(["这是一段超过三十个字符的正文内容（由12条相关知识归纳）"],
                               [1, 2, 3], "路径", "kw")
    assert "由12条" not in out


def test_7_l3_concept_with_template_no_v2():
    pl = PulseLiver.__new__(PulseLiver)
    assert pl._m229_template_v2("正文（由8条相关知识归纳）") == ""


def test_8_l3_concept_clean_v2():
    pl = PulseLiver.__new__(PulseLiver)
    assert pl._m229_template_v2("干净正文") == "v2"
