# -*- coding: utf-8 -*-
"""★493.240-r2：冷盘路由 + P5 同值自愈 + P7 斜杠（不启框架）。"""
import json
import threading
import types

import pyarrow as pa
import pyarrow.parquet as pq

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _route_pool(node):
    """真实 _determine_pool；写冷盘打桩，只验路由与计数。"""
    p = PulseNodePool.__new__(PulseNodePool)
    p._cold_storage_enabled = True
    p._cold_compacting = False
    p._m231c_startup_cold_error = None
    p._m231c_startup_cold_ready = types.SimpleNamespace(wait=lambda timeout=0: True)
    p._ensure_cold_index = lambda: None
    p.count_cold_parquet_files = lambda: 1
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold = {}, {}, {}
    p._cold_evicted = set()
    p._total_added = 0
    p._index_store = None
    p._cold_index = {}
    p._cold_write_buffer = []
    p._flush_cold_buffer_nodes = lambda buf: len(buf)
    p._write_cold_node_to_disk = lambda n: True
    _state = {"disk": {}}

    def _rebuild(allow_ids=None):
        for _i in (allow_ids or set()):
            p._cold_index[_i] = {}
            _state["disk"][_i] = {node.checksum}

    p._rebuild_cold_index = _rebuild
    p._m231c_cold_disk_index = lambda: (_state["disk"], set(), True)
    p._update_index_on_add = lambda n: None
    p._enforce_capacity = lambda: None
    p.resonance_engine = None
    p._log = lambda *a, **k: None
    return p


def _node(level, importance):
    return PulseNode(value="正文", keywords=["k"], source_organ="t240r2",
                     evol_level=level, importance=importance)


def test_route_l1c_goes_cold_disk():
    """L1/C → 冷盘：written_missing=1、in_cold_disk=1、evicted 含该 id。"""
    node = _node("L1", PulseNode.IMPORTANCE_C)
    p = _route_pool(node)
    st = p.load_batch_lazy([node])
    assert st["in_cold_disk"] == 1
    assert st["written_missing"] == 1
    assert node.node_id in p._cold_evicted


def test_route_l2b_goes_memory():
    """L2/B → 温池内存，不写冷盘。"""
    node = _node("L2", PulseNode.IMPORTANCE_B)
    p = _route_pool(node)
    st = p.load_batch_lazy([node])
    assert st["in_memory"] == 1
    assert st["written_missing"] == 0
    assert p._warm[node.node_id] is node


def test_route_l1a_goes_warm():
    """L1/A → 温池内存。"""
    node = _node("L1", PulseNode.IMPORTANCE_A)
    p = _route_pool(node)
    st = p.load_batch_lazy([node])
    assert st["in_memory"] == 1
    assert p._warm[node.node_id] is node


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
