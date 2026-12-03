# -*- coding: utf-8 -*-
"""★493.209：rebuild 孤儿白名单 + 压缩复活量化。"""
import json
import os
import threading

import nucleus.mnemosyne.PulseNodePool as pool_mod
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from organs.body.PulseLiver import PulseLiver


def _pool(tmp_path, prev_index=None, tomb=None):
    p = PulseNodePool.__new__(PulseNodePool)
    p._lock = threading.RLock()
    p._cold_dir = str(tmp_path / "cold")
    os.makedirs(p._cold_dir, exist_ok=True)
    p._cold_index = dict(prev_index or {})
    p._cold_index_loaded = True
    p._cold_write_buffer = []
    p._cold_index_stale = False
    p._m81_cold_cfg = lambda name, default: default
    p._m208_tomb = dict(tomb or {})
    p._m208_tomb_loaded = True
    p._log = lambda *a, **k: None
    return p


def test_1_whitelist_skips_tomb_and_orphan(tmp_path):
    pool_mod._LAST_209A_STATE[0] = None
    p = _pool(tmp_path, prev_index={"node:old": {"level": "L1"}},
              tomb={"node:tomb": {"ts": 1, "reason": "x"}})
    p._read_cold_all_rows = lambda: [
        ({"node_id": "node:tomb", "evol_level": "L1"}, "f", 0, 0),
        ({"node_id": "node:old", "evol_level": "L1"}, "f", 0, 1),
        ({"node_id": "node:orphan", "evol_level": "L1"}, "f", 0, 2),
    ]
    p._rebuild_cold_index()
    assert set(p._cold_index) == {"node:old"}
    d = json.load(open(str(tmp_path / "cold.index.json"), encoding="utf-8"))
    assert set(d) == {"node:old"}


def test_2_empty_prev_falls_back_to_full(tmp_path):
    pool_mod._LAST_209A_STATE[0] = None
    p = _pool(tmp_path, prev_index={}, tomb={"node:tomb": {"ts": 1, "reason": "x"}})
    p._read_cold_all_rows = lambda: [
        ({"node_id": "node:tomb", "evol_level": "L1"}, "f", 0, 0),
        ({"node_id": "node:a", "evol_level": "L1"}, "f", 0, 1),
        ({"node_id": "node:b", "evol_level": "L1"}, "f", 0, 2),
    ]
    p._rebuild_cold_index()
    assert set(p._cold_index) == {"node:a", "node:b"}


class _KAL:
    def __init__(self, nodes):
        self.nodes = list(nodes)

    def query_nodes(self, evol_level=None, limit=10000):
        return list(self.nodes)


def _liver(nodes, idx_ids=None):
    pl = PulseLiver.__new__(PulseLiver)
    pl._kal = _KAL(nodes)
    pl.node_pool = type("P", (), {"_m187_cold_index_ids": lambda self: list(idx_ids or [])})()
    pl.LOGS = []
    pl._log = lambda lv, msg: pl.LOGS.append(str(msg))
    return pl


def test_3_note_then_report_intersection():
    pl = _liver([type("N", (), {"node_id": "node:a"})(),
                 type("N", (), {"node_id": "node:b"})()], idx_ids=["node:a", "node:z"])
    for i in range(8):
        pl._m209_note_deleted("node:d%d" % i)
    pl._m209_note_deleted("node:a")
    pl._m209_report_resurrection()
    assert any("[493.209B] 冷索引残留" in m and "上轮删 9 条" in m and "仍可召回 1 条" in m
               for m in pl.LOGS), pl.LOGS


def test_4_ring_keeps_three_rounds():
    pl = _liver([])
    for r in range(3):
        for i in range(8):
            pl._m209_note_deleted("node:r%d_%d" % (r, i))
        pl._m209_report_resurrection()
    assert len(pl._m209_last_deleted) == 3


def test_5_less_than_8_no_log():
    pl = _liver([])
    for i in range(3):
        pl._m209_note_deleted("node:s%d" % i)
    pl._m209_report_resurrection()
    assert not any("[493.209B]" in m for m in pl.LOGS), pl.LOGS
