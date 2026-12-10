# -*- coding: utf-8 -*-
"""★493.297 刀4：删除点接清边（只删指向被删节点的边，其他一条不动）。"""
from __future__ import annotations

import os
import threading

import config
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _rm_pool(tmp_path):
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold, p._instinct = {}, {}, {}, {}
    p._level_index = {"L1": set()}
    p._path_index = {}
    p._cold_storage_enabled = True
    p._cold_dir = str(tmp_path / "cold")
    os.makedirs(p._cold_dir, exist_ok=True)
    p._cold_evicted = set()
    p._cold_index = {}
    p._cold_index_loaded = True
    p._cold_write_buffer = []
    p._cold_index_stale = False
    p._m81_cold_cfg = lambda name, default: default
    p._dual_write_neo4j_node = lambda *a, **k: None
    p._log = lambda *a, **k: None
    p._m208_tomb = {}
    p._m208_tomb_loaded = True
    p._m208_flush_tombstone = lambda force=False: None
    p._m294_blocked_replay = 0
    p._m294_revived = 0
    p._m294_blocked_samples = []
    p._m293_doomed_ids = {}
    p._m293_edge_purged = 0
    p._m297_sweep_offset = 0
    p._total_removed = 0
    p.resonance_engine = None
    p._index_store = None
    p._semantic_index_valid = False
    return p


def _n_node(nid, val="正文"):
    n = PulseNode(value=val, keywords=["k"], space_path="/x", evol_level="L1", source_organ="PulseA")
    n.node_id = nid
    return n


def test_297_remove_purges_inbound_edges_only(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M102_VECTOR_CASCADE_REMOVE", False, raising=False)
    p = _rm_pool(tmp_path)
    a = _n_node("node:a"); b = _n_node("node:b"); c = _n_node("node:c")
    a.linked_nodes = ["node:b", "node:c"]
    a.semantic_relations = [
        {"target_node_id": "node:b", "relation_type": "causal", "strength": 0.6},
        {"target_node_id": "node:c", "relation_type": "causal", "strength": 0.6},
    ]
    p._hot.update({"node:a": a, "node:b": b, "node:c": c})
    p._level_index["L1"] = {"node:a", "node:b", "node:c"}
    assert p.remove("node:b") is True
    assert a.linked_nodes == ["node:c"], a.linked_nodes
    assert [r["target_node_id"] for r in a.semantic_relations] == ["node:c"]
    assert p._m293_doomed_ids.get("node:b")
