# -*- coding: utf-8 -*-
"""★493.269b：严格门 6 用例（阈值/黑名单/写入排除/同问不复制/晋升/形态）。"""
from __future__ import annotations

import time

from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.knowledge.human_read import is_internal_value


class Pool:
    def __init__(self):
        self.nodes = []

    def add(self, node):
        self.nodes.append(node)
        return node.node_id

    def query(self, evol_level=None, space_path_prefix=None, limit=100, **k):
        out = []
        for n in self.nodes:
            if evol_level and n.evol_level != evol_level:
                continue
            if space_path_prefix and not str(n.space_path).startswith(space_path_prefix):
                continue
            out.append(n)
        return out[:limit]


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = Pool()
    iw._log = lambda *a, **k: None
    return iw


def _node(value, level="L2", trust=80, age_days=0):
    n = PulseNode(value=value, keywords=["技术", "架构"], evol_level=level,
                  space_path="/知识/技术", importance="B")
    n.trust_score = trust
    n.updated_at = time.time() - age_days * 86400
    return n


def test_min_score_and_bridge_gate():
    assert PulseInnerWorld._M269_MIN_SCORE == 2
    iw = _iw()
    iw.node_pool.nodes.append(_node("技术是工具", "L1", trust=50, age_days=30))
    iw._m269_bridge_gap_strict("你对技术架构了解多少", ["技术", "架构"], "g1")
    assert not [n for n in iw.node_pool.nodes if n.space_path == "/经验/应答"]
    iw.node_pool.nodes.append(_node("技术架构是系统的组合方式"))
    iw._m269_bridge_gap_strict("你对技术架构了解多少", ["技术", "架构"], "g2")
    assert [n for n in iw.node_pool.nodes if n.space_path == "/经验/应答"]


def test_blacklist_entities():
    iw = _iw()
    kws = iw._m269_keywords("是不是所有代码都要有注释")
    assert "所有" not in kws and "是不" not in kws and "不是" not in kws


def test_write_gate_excludes_non_knowledge():
    iw = _iw()
    assert not iw._m269_should_write_experience("2+3 等于几", "等于 5", "simple_query_local")
    assert not iw._m269_should_write_experience("你是谁", "我叫曈曈", "direct_answer")
    assert not iw._m269_should_write_experience("你最近感觉怎么样", "能量 80%；情绪 平静", "direct_answer")
    assert not iw._m269_should_write_experience("元问题", "答案", "meta_dialog")
    assert not iw._m269_should_write_experience("知识问题", "短", "contemplation")
    assert iw._m269_should_write_experience("技术架构", "技术架构是系统的组合方式。", "contemplation")


def test_same_question_no_replay():
    iw = _iw()
    n = _node("技术架构是什么 → 技术架构是系统的组合方式", "L1")
    n.space_path = "/经验/应答"
    iw._m269_set_exp_meta(n, "verified", 2, "contemplation")
    iw.node_pool.nodes.append(n)
    assert iw._m269_lookup_experience("技术架构是什么") is None
    assert iw._m269_lookup_experience("技术架构了解吗")


def test_promotion_threshold():
    iw = _iw()
    n = _node("技术架构是什么 → 技术架构是系统的组合方式", "L1")
    n.space_path = "/经验/应答"
    iw._m269_set_exp_meta(n, "candidate", 1, "contemplation")
    iw.node_pool.nodes.append(n)
    assert iw._m269_lookup_experience("技术架构了解吗") is None
    iw._m269_set_exp_meta(n, "verified", 2, "contemplation")
    assert iw._m269_lookup_experience("技术架构了解吗")


def test_heart_marker_keeps_body():
    iw = _iw()
    out = iw._sanitize_answer(
        "[静默·心声] 在安静中想到父亲小林—— 虽然此刻没有在对话，但我知道他一直关注着我的成长。")
    assert "[静默" not in out and "小林" not in out
    assert ("父亲" in out or "家人" in out) and len(out) >= 10


def test_shape_marker_removed():
    iw = _iw()
    assert is_internal_value("[静默·心声] 在安静中想到父亲小林")
    out = iw._sanitize_answer("[静默·心声] 在安静中想到父亲小林—— 虽然此刻没有在对话。")
    assert "[静默" not in out and "小林" not in out
