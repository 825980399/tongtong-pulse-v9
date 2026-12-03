# -*- coding: utf-8 -*-
"""★493.216A：知识树路径注册前过滤（碎片/超深/重复段）。"""
import os

from nucleus.mnemosyne.KnowledgeTree import KnowledgeTree


def _kt():
    return KnowledgeTree()


def test_1_normal_path_accepted():
    kt = _kt()
    kt.register_path("/深度学习/神经网络")
    st = kt._path_stats
    assert st["/深度学习/神经网络"]["count"] == 1
    assert st["/深度学习"]["count"] == 1
    assert st["/"]["count"] >= 1


def test_2_single_char_segment_rejected():
    kt = _kt()
    kt.register_path("/A/方法")
    assert "/A/方法" not in kt._path_stats


def test_3_fragment_word_rejected():
    kt = _kt()
    kt.register_path("/代码片段/分析")
    assert "/代码片段/分析" not in kt._path_stats


def test_4_depth_boundary():
    kt = _kt()
    ten = "/" + "/".join("段%d" % i for i in range(10))
    eleven = "/" + "/".join("段%d" % i for i in range(11))
    kt.register_path(ten)
    kt.register_path(eleven)
    assert ten in kt._path_stats
    assert eleven not in kt._path_stats


def test_5_duplicate_segment_rejected():
    kt = _kt()
    kt.register_path("/肝脏/肝脏/代谢")
    assert "/肝脏/肝脏/代谢" not in kt._path_stats


def test_6_batch_mixed_counts():
    kt = _kt()
    ok = ["/深度学习/神经网络", "/医学/肝脏", "/自然/动物"]
    bad = ["/A/方法", "/肝脏/肝脏/代谢"]
    n = kt.register_paths_batch(ok + bad)
    assert n == 3
    for p in ok:
        assert p in kt._path_stats
    for p in bad:
        assert p not in kt._path_stats


def test_7_ancestor_cascade_unchanged():
    # 注：任务书示例用 /A/B，但单字符段 "A" 按 493.216A 判据属碎片（is_path_fragment_word=True），
    #   会被注册前过滤拒绝；改用合法路径验证祖先级联语义不变。
    kt = _kt()
    base_a = kt._path_stats["/架构"]["count"] if "/架构" in kt._path_stats else 0
    kt.register_path("/架构/设计")
    assert kt._path_stats["/架构"]["count"] == base_a + 1
    assert kt._path_stats["/架构/设计"]["count"] == 1


def test_8_main_still_calls_batch():
    src = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "main.py"),
               encoding="utf-8").read()
    assert "register_paths_batch" in src
