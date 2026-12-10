# -*- coding: utf-8 -*-
"""★493.300 刀1：清边循环必须扫满一圈才退出（offset 不持久化）。"""
from __future__ import annotations

import threading

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _pool():
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold, p._instinct = {}, {}, {}, {}
    p._level_index = {"L1": set()}
    p._path_index = {}
    p._cold_storage_enabled = True
    p._cold_index = {}
    p._cold_evicted = set()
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


def _src(p, nid, target=None):
    n = PulseNode(value="s", keywords=["k"], space_path="/x", evol_level="L2", source_organ="P")
    n.node_id = nid
    if target:
        n.linked_nodes = [target]
        n.semantic_relations = [{"target_node_id": target}]
    p._hot[nid] = n


def test_300_edge_on_8000th_source_is_cleared():
    p = _pool()
    for i in range(7999):
        _src(p, f"node:s{i:05d}")
    _src(p, "node:s07999", "node:x")
    st = p._m298_sweep_orphan_edges(dry_run=False)
    assert st["cleared"] == 2 and st["edges_after"] == 0
    assert "node:x" in p._m293_doomed_ids


def test_300_empty_pool_loops_full_circle():
    p = _pool()
    for i in range(14452):
        _src(p, f"node:e{i:05d}")
    st = p._m298_sweep_orphan_edges(dry_run=False)
    assert st["loop_rounds"] == (14452 + 499) // 500 == 29


def test_300_dry_run_still_read_only():
    p = _pool()
    _src(p, "node:a", "node:x")
    st = p._m298_sweep_orphan_edges(dry_run=True)
    assert st["targets"] == 1 and p._m293_doomed_ids == {}
    assert p._hot["node:a"].linked_nodes == ["node:x"]
