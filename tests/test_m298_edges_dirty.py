# -*- coding: utf-8 -*-
"""★493.298 刀2：清边进盘（edges_dirty 只影响"写不写"，不改 checksum 公式）。"""
from __future__ import annotations

import threading

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


def _node(nid, edges):
    n = PulseNode(value="正文", keywords=["k"], space_path="/x", evol_level="L1", source_organ="P")
    n.node_id = nid
    n.linked_nodes = list(edges)
    n.semantic_relations = [{"target_node_id": t, "relation_type": "causal"} for t in edges]
    n._update_checksum()
    return n


def _pool():
    p = PulseNodePool.__new__(PulseNodePool)
    p._hot, p._warm, p._cold, p._instinct = {}, {}, {}, {}
    p._m293_doomed_ids = {}
    p._m293_edge_purged = 0
    p._log = lambda *a, **k: None
    return p


def test_298_purge_marks_edges_dirty_and_checksum_unchanged():
    p = _pool()
    a = _node("node:a", ["node:dead"])
    _old_checksum = a.checksum
    p._m293_doomed_ids["node:dead"] = True
    p._m293_purge_inbound_edges([a])
    assert a.linked_nodes == [] and a.semantic_relations == []
    assert a.edges_dirty is True
    assert a.checksum == _old_checksum, "刀2 红线：不许改 checksum 公式"


def test_298_changed_nodes_includes_dirty_even_if_checksum_same():
    snap = PulseSnapshot.__new__(PulseSnapshot)
    a = _node("node:a", [])
    snap._last_saved_nodes_map = {"node:a": a.checksum}
    a.edges_dirty = True
    changed, _ids = snap._get_changed_nodes([a])
    assert [n.node_id for n in changed] == ["node:a"]


def test_298_saved_map_clears_dirty_only_after_success_path():
    snap = PulseSnapshot.__new__(PulseSnapshot)
    a = _node("node:a", [])
    a.edges_dirty = True
    b = _node("node:b", [])
    snap._update_saved_nodes_map([a, b])
    assert a.edges_dirty is False
    assert b.edges_dirty is False


def test_298_clean_node_not_in_changed():
    snap = PulseSnapshot.__new__(PulseSnapshot)
    a = _node("node:a", [])
    snap._last_saved_nodes_map = {"node:a": a.checksum}
    changed, _ids = snap._get_changed_nodes([a])
    assert changed == []
