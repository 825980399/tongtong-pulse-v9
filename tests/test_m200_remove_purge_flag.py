# -*- coding: utf-8 -*-
"""★493.200：remove 冷键参数化 / 启动清理全量口径 / 冷化阈值上调 / 放行日志方向。"""
import os
import sys
import tempfile
import threading
import types

import config
import main as main_mod
import nucleus.mnemosyne.PulseSnapshot as PSMOD
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

_cleanup = main_mod.PulseFramework._cleanup_legacy_noise_nodes
PSMOD._snapshot_path_whitelist_enabled = lambda: False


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


def _node(nid, path="/x", val="正文"):
    n = PulseNode(value=val, keywords=["k"], space_path=path, evol_level="L1",
                  source_organ="t200")
    n.node_id = nid
    return n


def test_1_default_remove_keeps_cold_key(tmp_path):
    n = _node("node:h1")
    p = _mk(tmp_path, cold_ids=("node:c1",), mem_nodes=[n])
    assert p.remove("node:h1") is True
    assert "node:c1" in p._cold_index


def test_2_purge_true_deletes_key_and_file(tmp_path):
    p = _mk(tmp_path, cold_ids=("node:c1",))
    p._cold_evicted = {"node:c1"}
    assert p.remove("node:c1", purge_cold_index=True) is True
    assert "node:c1" not in (p._cold_index or {})
    p.flush_cold_index(force=True)
    assert "node:c1" not in (tmp_path / "cold.index.json").read_text(encoding="utf-8")


def test_3_orphan_default_false_returns_false(tmp_path):
    p = _mk(tmp_path, cold_ids=("node:c1",))
    p._cold_evicted = set()          # 孤儿 = 既不在池也不在驱逐登记，仅冷索引有键
    assert p.remove("node:c1") is False
    assert "node:c1" in p._cold_index


def test_4_orphan_purge_true_returns_true(tmp_path):
    p = _mk(tmp_path, cold_ids=("node:c1",))
    p._cold_evicted = set()
    assert p.remove("node:c1", purge_cold_index=True) is True
    assert "node:c1" not in p._cold_index
    assert p._total_removed == 1


def test_5_cleanup_uses_full_view_and_purge_true():
    noise = _node("node:n1", path="/日常/视频(拼音)")
    calls = {"purge": [], "query": 0, "flush": 0, "mark": 0}

    class _P:
        def get_all_including_evicted(self):
            return [noise]

        def _m187_cold_index_ids(self):
            return ["node:n1"]

        def remove(self, nid, purge_cold_index=False):
            calls["purge"].append((nid, purge_cold_index))
            return True

        def query(self, **kw):
            calls["query"] += 1
            return []

        def flush_cold_index(self, force=False):
            calls["flush"] += 1
            return (True, 0.0)

    logs = []
    ns = types.SimpleNamespace(
        node_pool=_P(), _log=lambda lv, m: logs.append(str(m)),
        snapshot=types.SimpleNamespace(mark_legal_shrink=lambda *a, **k: calls.__setitem__("mark", calls["mark"] + 1)))
    _cleanup(ns)
    assert calls["purge"] == [("node:n1", True)]
    assert calls["query"] == 0
    assert any("真删1个L1节点（标记0个）" in m for m in logs), logs


def test_6_full_view_failure_falls_back_to_query():
    noise = _node("node:n2", path="/A/A")

    class _P:
        def get_all_including_evicted(self):
            raise RuntimeError("boom")

        def query(self, **kw):
            return [noise]

        def remove(self, nid, purge_cold_index=False):
            return True

        def flush_cold_index(self, force=False):
            return (True, 0.0)

    logs = []
    ns = types.SimpleNamespace(node_pool=_P(), _log=lambda lv, m: logs.append(str(m)),
                               snapshot=types.SimpleNamespace(mark_legal_shrink=lambda *a, **k: None))
    _cleanup(ns)
    assert any("回退 query 路径" in m for m in logs), logs
    assert any("真删1个" in m for m in logs), logs


def test_7_cold_cache_threshold_8000():
    assert config.RUNTIME_PARAMS["nodepool_max_cold_cache"] == 8000
    assert PulseNodePool()._max_cold_cache == 8000


class _Pool2:
    def __init__(self, nodes):
        self.n = list(nodes)

    def get_all(self):
        return list(self.n)

    def get_all_including_evicted(self):
        return list(self.n)


def _snap(tmp_path):
    s = PulseSnapshot(str(tmp_path / "snap.json"))
    s._use_parquet = True
    s.LOGS = []
    s._log = lambda lv, msg: s.LOGS.append(str(msg))
    return s


def test_8_growth_direction_no_release_log(tmp_path):
    s = _snap(tmp_path)
    base = [PulseNode(value="v%d" % i, keywords=["k"], source_organ="t200",
                      evol_level="L1") for i in range(150)]
    s.node_pool = _Pool2(base)
    s._save_parquet_locked()
    s._save_parquet_locked()
    s.node_pool = _Pool2(base + [PulseNode(value="x%d" % i, keywords=["k"],
                                           source_organ="t200", evol_level="L1")
                                 for i in range(10)])
    s.mark_legal_shrink(160)
    s._save_parquet_locked()
    assert not any("[493.199] 合法缩容放行" in m for m in s.LOGS), s.LOGS
