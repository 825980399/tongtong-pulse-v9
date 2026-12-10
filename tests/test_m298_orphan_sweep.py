# -*- coding: utf-8 -*-
"""★493.298 刀1：悬空边靶扫描与清理（dry-run 与真跑同一路径）。"""
from __future__ import annotations

import threading

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _pool(links_into=None):
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold, p._instinct = {}, {}, {}, {}
    p._level_index = {"L1": set()}
    p._path_index = {}
    p._cold_storage_enabled = True
    p._cold_index = {}
    p._cold_index_loaded = True
    p._cold_evicted = set()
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
    p.__dict__["get_all"] = lambda: list(p._hot.values()) + list(p._warm.values()) + \
        list(p._cold.values()) + list(p._instinct.values())
    for nid in (links_into or {}):
        n = PulseNode(value="正文", keywords=["k"], space_path="/x", evol_level="L1",
                      source_organ="P")
        n.node_id = nid
        p._hot[nid] = n
        p._level_index["L1"].add(nid)
    return p


def _src(p, nid, targets):
    n = PulseNode(value="源", keywords=["k"], space_path="/x", evol_level="L2", source_organ="P")
    n.node_id = nid
    n.linked_nodes = list(targets)
    n.semantic_relations = [{"target_node_id": t, "relation_type": "causal", "strength": 0.5}
                            for t in targets]
    p._hot[nid] = n
    return n


def test_298_find_counts_orphan_targets():
    p = _pool()
    for i in ("a", "b", "c"):
        _src(p, f"node:{i}", ["node:x"])
    assert p._m298_find_orphan_targets() == {"node:x": 6}   # linked + sem 各 3 条


def test_298_dry_run_writes_nothing():
    p = _pool()
    a = _src(p, "node:a", ["node:x"])
    stat = p._m298_sweep_orphan_edges(dry_run=True)
    assert stat["targets"] == 1 and stat["edges_before"] == 2
    assert a.linked_nodes == ["node:x"] and p._m293_doomed_ids == {}


def test_298_real_run_clears_edges():
    p = _pool()
    a = _src(p, "node:a", ["node:x"])
    b = _src(p, "node:b", ["node:x"])
    stat = p._m298_sweep_orphan_edges(dry_run=False)
    assert p._m293_doomed_ids.get("node:x")
    assert a.linked_nodes == [] and b.linked_nodes == []
    assert stat["edges_after"] == 0


def test_298_1200_sources_cleared_within_3_rounds():
    p = _pool()
    for i in range(1200):
        _src(p, f"node:s{i:04d}", ["node:x"])
    stat = p._m298_sweep_orphan_edges(dry_run=False)
    assert stat["edges_after"] == 0
    assert stat["rounds"] <= 3


def test_298_second_run_exits_early():
    p = _pool()
    _src(p, "node:a", ["node:x"])
    p._m298_sweep_orphan_edges(dry_run=False)
    stat2 = p._m298_sweep_orphan_edges(dry_run=False)
    assert stat2["cleared"] == 0 and stat2["rounds"] == 0


def test_298_cold_source_does_not_crash():
    p = _pool()
    p._cold_index = {f"node:c{i}": {"level": "L1"} for i in range(5)}
    stat = p._m298_sweep_orphan_edges(dry_run=True)
    assert stat["cold_source_unscanned"] > 0
