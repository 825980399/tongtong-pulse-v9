# -*- coding: utf-8 -*-
"""★493.208：冷删持久化（批量 force）+ 冷墓碑三路排除。"""
import json
import os
import threading
import time
import types

import main as main_mod
import nucleus.mnemosyne.PulseNodePool as pool_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool

_cleanup = main_mod.PulseFramework._cleanup_legacy_noise_nodes


def _pool(tmp_path, index=None, tomb=None):
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold = {}, {}, {}
    p._level_index = {"L1": set()}
    p._path_index = {}
    p._total_removed = 0
    p._cold_storage_enabled = True
    p._cold_dir = str(tmp_path / "cold")
    os.makedirs(p._cold_dir, exist_ok=True)
    p._cold_evicted = set()
    p._cold_index = dict(index or {})
    p._cold_index_loaded = True
    p._cold_write_buffer = []
    p._cold_index_stale = False
    p._m81_cold_cfg = lambda name, default: default
    p._dual_write_neo4j_node = lambda *a, **k: None
    p._log = lambda *a, **k: None
    p._m208_tomb = dict(tomb or {})
    p._m208_tomb_loaded = True
    return p


def _node(nid, path="/x", val="正文", organ="肝", trust=40.0, age_days=40.0):
    n = PulseNode(value=val, keywords=["k"], space_path=path, evol_level="L1",
                  source_organ=organ)
    n.node_id = nid
    n.trust_score = trust
    n.created_at = time.time() - age_days * 86400
    return n


def test_1_add_load_flush(tmp_path):
    p = _pool(tmp_path)
    p._m208_tomb_loaded = False
    p._m208_tomb = {}
    p._m208_add_tombstone("node:t1", "purge")
    assert "node:t1" in p._m208_load_tombstone()
    p._m208_flush_tombstone(force=True)
    d = json.load(open(str(tmp_path / "cold.tombstone.json"), encoding="utf-8"))
    assert "node:t1" in d and "ts" in d["node:t1"] and d["node:t1"]["reason"] == "purge"


def test_2_purge_hit_no_per_record_persist(tmp_path, monkeypatch):
    p = _pool(tmp_path, index={"node:a": {"level": "L1"}})
    cnt = {"persist": 0}
    monkeypatch.setattr(p, "_m343_persist_cold_index",
                        lambda force=False: (cnt.__setitem__("persist", cnt["persist"] + 1), (False, None))[1])
    assert p._m198_purge_cold_index("node:a") is True
    assert "node:a" not in p._cold_index
    assert "node:a" in p._m208_tomb
    assert cnt["persist"] == 0


def test_3_purge_missing_key_still_tombstoned(tmp_path):
    p = _pool(tmp_path, index={})
    assert p._m198_purge_cold_index("node:orphan") is False
    assert "node:orphan" in p._m208_tomb


def test_4_rebuild_skips_tombstone(tmp_path):
    p = _pool(tmp_path, index={}, tomb={"node:tomb": {"ts": 1, "reason": "x"}})
    rows = [({"node_id": "node:tomb", "evol_level": "L1"}, "f1", 0, 0),
            ({"node_id": "node:ok", "evol_level": "L1"}, "f1", 0, 1)]
    p._read_cold_all_rows = lambda: rows
    p._rebuild_cold_index()
    assert set(p._cold_index) == {"node:ok"}
    d = json.load(open(str(tmp_path / "cold.index.json"), encoding="utf-8"))
    assert set(d) == {"node:ok"}


def test_5_index_ids_exclude_tombstone(tmp_path):
    p = _pool(tmp_path, index={}, tomb={"node:tomb": {"ts": 1, "reason": "x"}})
    with open(str(tmp_path / "cold.index.json"), "w", encoding="utf-8") as f:
        json.dump({"node:tomb": {}, "node:ok": {}}, f)
    ids = p._m187_cold_index_ids()
    assert "node:tomb" not in ids and "node:ok" in ids


def test_6_record_eviction_refuses_tombstone(tmp_path):
    p = _pool(tmp_path, index={}, tomb={"node:tomb": {"ts": 1, "reason": "x"}})
    n = _node("node:tomb")
    p._m343_record_eviction(n, "cold_pool")
    assert "node:tomb" not in p._cold_index
    assert not os.path.exists(p._m343_evict_log_path())


def test_7_debris_flush_after_delete(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seq = []

    class _KAL:
        def get_all_including_evicted(self):
            return [_node("node:d1", path="/综合/x",
                          val="短摘要（由 20 条认知融合而成）", trust=40.0)]

        def remove_node(self, nid, **kw):
            seq.append(("del", kw.get("purge_cold_index")))
            return True

    from organs.body.PulseKidney import PulseKidney
    k = PulseKidney.__new__(PulseKidney)
    k._kal = _KAL()
    k.l1_max_age_days = 30.0
    k.knowledge_tree = None
    k.LOGS = []
    k._log = lambda lv, m: k.LOGS.append(str(m))
    k.node_pool = types.SimpleNamespace(
        flush_cold_index=lambda force=False: seq.append(("flush_idx", force)),
        _m208_flush_tombstone=lambda force=False: seq.append(("flush_tomb", force)))
    k._m207_is_fusion_debris = lambda n: PulseKidney._m207_is_fusion_debris(k, n)
    assert k._m207_purge_fusion_debris() == 1
    assert seq[0][0] == "del" and ("flush_idx", True) in seq and ("flush_tomb", True) in seq


def test_8_cleanup_flushes_tombstone(tmp_path):
    def _run(nodes):
        calls = {"tomb": 0, "flush": 0}

        class _P:
            def get_all_including_evicted(self):
                return list(nodes)

            def _m187_cold_index_ids(self):
                return []

            def remove(self, nid, purge_cold_index=False):
                return True

            def flush_cold_index(self, force=False):
                calls["flush"] += 1
                return (True, 0.0)

            def _m208_flush_tombstone(self, force=False):
                calls["tomb"] += 1
        logs = []
        ns = types.SimpleNamespace(node_pool=_P(), _log=lambda lv, m: logs.append(str(m)),
                                   snapshot=types.SimpleNamespace(mark_legal_shrink=lambda *a, **k: None))
        _cleanup(ns)
        return calls

    noise = _node("node:n1", path="/日常/视频(拼音)")
    c1 = _run([noise])
    assert c1["flush"] == 1 and c1["tomb"] == 1
    c0 = _run([])
    assert c0["flush"] == 0 and c0["tomb"] == 0
