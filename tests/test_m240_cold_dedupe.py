# -*- coding: utf-8 -*-
"""★493.240：冷热双份根因修复最小复现（不启框架）。"""
import json
import threading
import types

import pyarrow as pa
import pyarrow.parquet as pq

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _base_pool():
    p = PulseNodePool.__new__(PulseNodePool)
    p._cold_storage_enabled = True
    p._hot = {}
    p._warm = {}
    p._cold = {}
    p._cold_evicted = set()
    p._total_added = 0
    p._cold_compacting = False
    p._m231c_startup_cold_error = None
    p._m231c_startup_cold_ready = types.SimpleNamespace(wait=lambda timeout=0: True)
    p._ensure_cold_index = lambda: None
    p.count_cold_parquet_files = lambda: 0
    p._lock = threading.RLock()
    p._m231c_cold_disk_index = lambda: ({}, set(), True)
    p._determine_pool = lambda node: p._cold
    p._enforce_capacity = lambda: None
    p.resonance_engine = None
    p._log = lambda *a, **k: None
    return p


def test_s7a_main_node_goes_memory_not_cold_disk():
    """主库已有且被标 evicted → 进内存、清 evicted、不写冷盘。"""
    p = _base_pool()
    node = PulseNode(value="正文", keywords=["k"], source_organ="t240",
                     evol_level="L1", importance=PulseNode.IMPORTANCE_C)
    p._cold_evicted.add(node.node_id)
    writes, indexed = [], []
    p._write_cold_node_to_disk = lambda n: writes.append(n.node_id) or True
    p._update_index_on_add = lambda n: indexed.append(n.node_id)
    stat = p.load_batch_lazy([node])
    assert writes == []
    assert p._cold[node.node_id] is node
    assert node.node_id not in p._cold_evicted
    assert indexed == [node.node_id]
    assert stat["in_memory"] == 1
    assert stat["drop_evicted_in_main"] == 1


def test_s7b_same_value_drift_heals_without_conflict():
    """同 value 不同 checksum → healed=1、无冲突、行字段被主库刷新。"""
    p = PulseNodePool.__new__(PulseNodePool)
    row = {"node_id": "node:drift", "value": json.dumps("同一正文"),
           "checksum": "oldck", "evol_level": "L1", "importance": "C",
           "version": 1, "updated_at": 1.0}
    rows = [(row, "/tmp/a.parquet", 0, 0)]
    main_rows = {"node:drift": {"node_id": "node:drift", "value": "同一正文",
                                "checksum": "newck", "evol_level": "L2",
                                "importance": "A", "version": 2, "updated_at": 2.0}}
    sel, conf, stat = p._cold_select_rows(rows, {"node:drift": "newck"}, set(),
                                          main_rows=main_rows)
    assert conf == []
    assert stat["healed"] == 1
    assert sel["node:drift"][0]["checksum"] == "newck"
    assert sel["node:drift"][0]["evol_level"] == "L2"
    assert sel["node:drift"][0]["importance"] == "A"


def test_s7b_value_diff_still_fail_closed():
    """value 真不同 → 仍是 missing_current 冲突，不放宽。"""
    p = PulseNodePool.__new__(PulseNodePool)
    row = {"node_id": "node:bad", "value": json.dumps("旧正文"),
           "checksum": "oldck", "evol_level": "L1", "importance": "C",
           "version": 1, "updated_at": 1.0}
    rows = [(row, "/tmp/a.parquet", 0, 0)]
    main_rows = {"node:bad": {"node_id": "node:bad", "value": "新正文",
                              "checksum": "newck", "evol_level": "L1",
                              "importance": "C", "version": 2, "updated_at": 2.0}}
    sel, conf, stat = p._cold_select_rows(rows, {"node:bad": "newck"}, set(),
                                          main_rows=main_rows)
    assert stat["healed"] == 0
    assert conf and conf[0]["type"] == "missing_current"


def test_s7c_write_cold_rejects_main_node():
    """主库已有 id → 写冷返回 False，且不进入序列化/缓冲。"""
    p = PulseNodePool.__new__(PulseNodePool)
    p._cold_storage_enabled = True
    p._m240_main_ids = lambda: {"node:inmain"}
    p._cold_node_to_row = lambda n: (_ for _ in ()).throw(AssertionError("不应序列化"))
    node = PulseNode(value="正文", keywords=["k"], source_organ="t240",
                     evol_level="L1", importance=PulseNode.IMPORTANCE_C)
    node.node_id = "node:inmain"
    assert p._write_cold_node_to_disk(node) is False
    assert p._m240_skip_in_main == 1


def test_p7_cold_rows_file_uses_forward_slash(tmp_path):
    """P7：_cold_rows_with_files 返回的 file 统一正斜杠。"""
    tbl = pa.table({"node_id": ["node:z"], "value": ["v"], "evol_level": ["L1"]})
    pq.write_table(tbl, tmp_path / "a.parquet")
    p = PulseNodePool.__new__(PulseNodePool)
    p._cold_dir = str(tmp_path)
    rows, skipped = p._cold_rows_with_files()
    assert skipped == []
    assert rows and rows[0][1].endswith("/a.parquet")
    assert "\\" not in rows[0][1]
