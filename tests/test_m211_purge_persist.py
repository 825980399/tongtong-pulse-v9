# -*- coding: utf-8 -*-
"""★493.211：主淘汰穿死 / 墓碑落盘 / 退出落盘 / 统计口径 / compaction 脚本。"""
import json
import os
import sys
import time
import types

import pyarrow as pa
import pyarrow.parquet as pq

import main as main_mod
import nucleus.mnemosyne.PulseNodePool as pool_mod
from organs.body.PulseKidney import PulseKidney
from organs.body.PulseLiver import PulseLiver


class _KAL:
    def __init__(self, nodes):
        self.nodes = list(nodes)
        self.calls = []

    def count(self):
        return len(self.nodes)

    def get_all_including_evicted(self):
        return list(self.nodes)

    def remove_node(self, nid, **kw):
        self.calls.append((nid, kw))
        return True

    def upgrade_node_level(self, *a):
        pass


def _node(nid, trust=44.0, age_days=100.0, imp="C", act=0, path="/自我理解/消化知识"):
    return types.SimpleNamespace(
        node_id=nid, evol_level="L1", space_path=path, importance=imp,
        trust_score=trust, activation_count=act, state="active", ephemeral=False,
        value="正文", source_organ="肝",
        created_at=time.time() - age_days * 86400, frequency_signature=0.0)


def test_1_kidney_main_purge_purges_cold():
    k = PulseKidney.__new__(PulseKidney)
    k.node_pool = object()
    k._kal = _KAL([_node("node:k1")])
    k.knowledge_tree = None
    k.l1_max_age_days = 30.0
    k.l2_downgrade_age_days = 90.0
    k.pressure_threshold = 100000.0
    k._active_forget_enabled = False
    k._forget_candidates = {}
    k._biased_branches = []
    k._purge_check_count = 0
    k._total_purged = 0
    k._total_downgraded = 0
    k._log = lambda *a, **kw: None
    k._emit = lambda *a, **kw: None
    k._detect_bias = lambda nodes: None
    k._active_forget_scan = lambda nodes: None
    k._get_context_snapshot = lambda: {}
    k._m207_purge_fusion_debris = lambda: 0
    k._m207_is_core_doc = lambda n: False
    PulseKidney._on_purge_check(k, {})
    assert k._kal.calls and k._kal.calls[0][1].get("purge_cold_index") is True


def test_2_m198_flushes_tombstone_throttled():
    p = pool_mod.PulseNodePool.__new__(pool_mod.PulseNodePool)
    p._cold_dir = os.path.join(os.path.dirname(__file__), "..", "tmp_m211")
    p._cold_index = {"node:a": {"level": "L1"}}
    p._cold_index_loaded = True
    p._cold_write_buffer = []
    p._m81_cold_cfg = lambda name, default: default
    p._m208_tomb = {}
    p._m208_tomb_loaded = True
    import threading
    p._cold_buffer_lock = threading.RLock()
    calls = []
    p._m208_flush_tombstone = lambda force=False: calls.append(force)
    assert p._m198_purge_cold_index("node:a") is True
    assert calls == [False]


def test_3_skip_counts_excludes_core_docs():
    pl = PulseLiver.__new__(PulseLiver)
    l1 = [object()] * 8
    clean = [object()] * 3       # 3 普通可压缩
    code = []
    core = [object()] * 2
    a, b = pl._m211_skip_counts(l1, clean, code, core)
    assert a == 3 and b == 3


def test_4_exit_flush_forced_and_ordered():
    seq = []

    class _P:
        def _ensure_cold_index(self):
            seq.append("ensure")

        def flush_cold_index(self, force=False):
            seq.append(("idx", force))

        def _m208_flush_tombstone(self, force=False):
            seq.append(("tomb", force))

    ns = types.SimpleNamespace(node_pool=_P(), _log=lambda *a, **k: None)
    main_mod.PulseFramework._m211_exit_flush_cold(ns)
    assert seq == ["ensure", ("idx", True), ("tomb", True)]


def test_5_compact_script_dry_and_apply(tmp_path):
    root = tmp_path
    kdir = root / "data" / "knowledge"
    cold = kdir / "cold"
    cold.mkdir(parents=True)
    t = pa.table({"node_id": ["node:keep", "node:drop"], "value": ["a", "b"]})
    pq.write_table(t, str(cold / "part-0.parquet"))
    (kdir / "cold.index.json").write_text(json.dumps({"node:keep": {}}), encoding="utf-8")
    (kdir / "cold.tombstone.json").write_text(json.dumps({"node:drop": {}}), encoding="utf-8")

    sys.path.insert(0, os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "tools", "xingrui")))
    import cold_compact_211 as cc
    assert cc.main(["--root", str(root)]) == 0
    assert pq.read_table(str(cold / "part-0.parquet")).num_rows == 2   # dry-run 不动
    assert cc.main(["--root", str(root), "--apply"]) == 0
    files = [f for f in os.listdir(str(cold)) if f.endswith(".parquet")]
    assert files == ["part-0.parquet"]
    assert pq.read_table(str(cold / "part-0.parquet")).num_rows == 1
    assert any(d.startswith("_backup_") for d in os.listdir(str(cold)))
