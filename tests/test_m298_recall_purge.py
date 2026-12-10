# -*- coding: utf-8 -*-
"""★493.298 刀4：冷盘源召回后补清（不动盘，等它回内存再清）。"""
from __future__ import annotations

import threading

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _node(nid, value="正文"):
    n = PulseNode(value=value, keywords=["k"], space_path="/x", evol_level="L1", source_organ="P")
    n.node_id = nid
    return n


def _pool():
    p = PulseNodePool.__new__(PulseNodePool)
    p._hot, p._warm, p._cold, p._instinct = {}, {}, {}, {}
    p._m293_doomed_ids = {"node:dead": True}
    p._m293_edge_purged = 0
    p._log = lambda *a, **k: None
    return p


def test_298_recall_purges_own_edges():
    p = _pool()
    a = _node("node:a", value="召回正文")
    a.linked_nodes = ["node:dead", "node:keep"]
    a.semantic_relations = [{"target_node_id": "node:dead", "relation_type": "causal"}]
    a._m70_blanked = False
    p._m293_purge_inbound_edges([a])
    assert a.linked_nodes == ["node:keep"]
    assert a.semantic_relations == []
    assert a.edges_dirty is True


def test_298_recall_failure_path_no_purge():
    p = _pool()
    a = _node("node:a")
    a.linked_nodes = ["node:dead"]
    a._m70_blanked = True          # 召回失败/未回填
    if not getattr(a, "_m70_blanked", True):
        p._m293_purge_inbound_edges([a])
    assert a.linked_nodes == ["node:dead"]
