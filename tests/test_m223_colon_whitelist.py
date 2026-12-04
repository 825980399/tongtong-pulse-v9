# -*- coding: utf-8 -*-
"""★493.223B：设计文档末段冒号白名单。"""
from nucleus.mnemosyne.KnowledgeTree import KnowledgeTree


def test_1_design_doc_colon_allowed():
    kt = KnowledgeTree()
    p = "/自我/架构/设计文档/接口：约定"
    kt.register_path(p)
    assert p in kt._path_stats


def test_2_other_path_colon_rejected():
    kt = KnowledgeTree()
    p = "/其他/接口：约定"
    kt.register_path(p)
    assert p not in kt._path_stats


def test_3_too_deep_still_rejected():
    kt = KnowledgeTree()
    p = "/自我/架构/设计文档/" + "/".join("段%d" % i for i in range(9)) + "/接口：约定"
    kt.register_path(p)
    assert p not in kt._path_stats
