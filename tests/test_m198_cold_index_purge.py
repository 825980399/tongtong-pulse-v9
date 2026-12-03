# -*- coding: utf-8 -*-
"""★493.198A：冷索引真删穿透（remove 删索引键 + 清理后 force 落盘）。"""
import os
import threading
import types

import main as main_mod
import nucleus.mnemosyne.PulseNodePool as pool_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool

_cleanup = main_mod.PulseFramework._cleanup_legacy_noise_nodes


def _mk(tmp_path, cold_ids=(), mem_nodes=()):
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold = {}, {}, {}
    p._level_index = {"L1": set(), "L2": set(), "L3": set()}
    p._path_index = {}
    p._resonance_engine = None
    p.resonance_engine = None
    p._index_store = None
    p._total_removed = 0
    p._cold_storage_enabled = True
    p._cold_dir = str(tmp_path / "cold")
    os.makedirs(p._cold_dir, exist_ok=True)
    p._cold_evicted = set(cold_ids)
    p._cold_index = {i: {"evicted": True, "level": "L1"} for i in cold_ids}
    p._cold_index_loaded = True
    p._cold_write_buffer = []
    p._cold_index_stale = False
    p._m81_cold_cfg = lambda name, default: default
    p._dual_write_neo4j_node = lambda *a, **k: None
    p._log = lambda *a, **k: None
    for n in mem_nodes:
        p._hot[n.node_id] = n
        p._level_index["L1"].add(n.node_id)
    return p


def _node(nid, path="/x"):
    n = PulseNode(value="正文", keywords=["k"], space_path=path, evol_level="L1",
                  source_organ="t198")
    n.node_id = nid
    return n


def test_1_remove_purges_index_and_file(tmp_path):
    p = _mk(tmp_path, cold_ids=("node:c1",))
    assert p.remove("node:c1", purge_cold_index=True) is True
    assert "node:c1" not in (p._cold_index or {})
    p.flush_cold_index(force=True)
    idx = tmp_path / "cold.index.json"
    assert idx.exists()
    assert "node:c1" not in idx.read_text(encoding="utf-8")


def test_2_no_recall_after_purge(tmp_path):
    p = _mk(tmp_path, cold_ids=("node:c1",))
    p.get_all = lambda: []
    p._m70_batch_materialize = lambda xs: list(xs)
    called = {"n": 0}

    def _recall(ids, consume=False):
        called["n"] += 1
        return [_node(i) for i in ids]
    p.recall_cold_nodes_batch = _recall
    p.remove("node:c1", purge_cold_index=True)
    p.flush_cold_index(force=True)
    out = p.get_all_including_evicted()
    assert out == []
    assert called["n"] == 0


def test_3_index_none_no_crash(tmp_path):
    p = _mk(tmp_path, cold_ids=("node:c1",))
    p._cold_index = None
    assert p.remove("node:c1", purge_cold_index=True) is True


def test_4_hot_node_unchanged(tmp_path):
    n = _node("node:h1")
    p = _mk(tmp_path, mem_nodes=[n])
    assert p.remove("node:h1") is True
    assert "node:h1" not in p._hot
    assert "node:h1" not in (p._cold_index or {})


def test_5_zero_noise_no_force(tmp_path):
    calls = {"flush": 0}

    class _P:
        def get_all_including_evicted(self):
            return []

        def _m187_cold_index_ids(self):
            return []

        def query(self, **kw):
            return []

        def flush_cold_index(self, force=False):
            calls["flush"] += 1
            return (True, 0.0)

    logs = []
    ns = types.SimpleNamespace(node_pool=_P(), _log=lambda lv, m: logs.append(str(m)))
    _cleanup(ns)
    assert calls["flush"] == 0
    assert not any("旧噪音节点清理" in m for m in logs)
