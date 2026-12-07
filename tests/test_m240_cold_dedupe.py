# -*- coding: utf-8 -*-
"""★493.240-r2：冷盘路由 + P5 同值自愈 + P7 斜杠（不启框架）。"""
import json
import os
import threading
import time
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
                                "checksum": "newck", "evol_level": "L1",
                                "importance": "A", "version": 2, "updated_at": 2.0}}
    sel, conf, stat = p._cold_select_rows(rows, {"node:drift": "newck"}, set(),
                                          main_rows=main_rows)
    assert conf == []
    assert stat["healed"] == 1
    assert sel["node:drift"][0]["checksum"] == "newck"
    assert sel["node:drift"][0]["evol_level"] == "L1"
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
                              "importance": "C", "version": 2, "updated_at": 0.5}}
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


# ==================== ★493.240-r3：启动期同步前置 ====================

def _real_pool(tmp_path):
    p = PulseNodePool()
    p._cold_dir = str(tmp_path / "cold")
    os.makedirs(p._cold_dir, exist_ok=True)
    p._cold_storage_enabled = True
    p._cold_compacting = False
    p._cold_index = {}
    p._cold_index_loaded = True
    p._cold_index_stale = False
    p._cold_buffer_lock = threading.RLock()
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold = {}, {}, {}
    p._cold_evicted = set()
    p._cold_write_buffer = []
    p._level_index = {"L1": set(), "L2": set(), "L3": set()}
    p._path_index = {}
    p._total_added = 0
    p._index_store = None
    p._m231c_startup_cold_ready = threading.Event()
    p._m231c_startup_cold_ready.set()
    p._m231c_startup_cold_error = None
    p._m208_tomb = {}
    p._m208_tomb_loaded = True
    p._cold_last_flush_time = time.time()
    p._cold_write_count = 0
    p._cold_last_check_ts = 0.0
    p._m343_mark_flushed = lambda n: None
    p.maybe_compact_cold_storage = lambda max_files=None: {"triggered": False}
    return p


def _write_main(tmp_path, rows, level="L1"):
    d = tmp_path / "parquet" / f"evol_level={level}"
    d.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), d / "part.parquet")


def _write_cold_rows(tmp_path, rows):
    d = tmp_path / "cold"
    d.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), d / "p0.parquet")


def _node_with(nid, ck):
    n = PulseNode(value="正文", keywords=["k"], source_organ="t240r3",
                  evol_level="L1", importance=PulseNode.IMPORTANCE_C)
    n.node_id = nid
    n.checksum = ck
    return n


def test_r3_stale_without_missing_heals_at_startup(tmp_path):
    """冷盘 2 条漂移 + 零 missing → 启动同步 healed=2、写回 checksum、postcheck 通过。"""
    _write_main(tmp_path, [
        {"node_id": "node:d1", "value": "同一正文一", "checksum": "newck1",
         "importance": "A", "version": 2, "updated_at": 2.0},
        {"node_id": "node:d2", "value": "同一正文二", "checksum": "newck2",
         "importance": "A", "version": 2, "updated_at": 2.0},
    ], level="L1")
    _write_cold_rows(tmp_path, [
        {"node_id": "node:d1", "value": json.dumps("同一正文一"), "checksum": "oldck1",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0},
        {"node_id": "node:d2", "value": json.dumps("同一正文二"), "checksum": "oldck2",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0},
        {"node_id": "node:coldonly", "value": json.dumps("冷独有"), "checksum": "ckonly",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0},
    ])
    (tmp_path / "cold.index.json").write_text("{}", encoding="utf-8")
    (tmp_path / "cold.tombstone.json").write_text("{}", encoding="utf-8")
    p = _real_pool(tmp_path)
    seen = []
    _orig = p._rebuild_cold_index

    def _spy(*a, **k):
        _orig(*a, **k)
        seen.append(int(getattr(p, "_m240r3_last_healed", 0) or 0))

    p._rebuild_cold_index = _spy
    st = p.load_batch_lazy([_node_with("node:d1", "oldck1"),
                            _node_with("node:d2", "oldck2")])
    assert st["skipped_existing"] == 2
    assert st["written_missing"] == 0
    assert 2 in seen
    f = os.path.join(p._cold_dir, os.listdir(p._cold_dir)[0])
    rows = {r["node_id"]: r for r in pq.read_table(f).to_pylist()}
    assert rows["node:d1"]["checksum"] == "newck1"
    assert rows["node:d2"]["checksum"] == "newck2"
    assert "node:coldonly" in p._cold_index
    p._m231c_startup_cold_postcheck()


def test_r3_empty_index_rebuilds_full(tmp_path):
    """索引文件为 {}、冷盘 10 行、无墓碑 → 启动后索引 10 条。"""
    _write_main(tmp_path, [{"node_id": "node:other", "value": "x", "checksum": "ckother",
                            "importance": "C", "version": 1, "updated_at": 1.0}])
    _write_cold_rows(tmp_path, [
        {"node_id": f"node:c{i}", "value": json.dumps("v%d" % i),
         "checksum": f"ck{i}", "evol_level": "L1", "importance": "C",
         "version": 1, "updated_at": 1.0}
        for i in range(10)])
    (tmp_path / "cold.index.json").write_text("{}", encoding="utf-8")
    (tmp_path / "cold.tombstone.json").write_text("{}", encoding="utf-8")
    p = _real_pool(tmp_path)
    st = p.load_batch_lazy([_node_with(f"node:c{i}", f"ck{i}") for i in range(10)])
    assert st["skipped_existing"] == 10
    assert len(p._cold_index) == 10
    p._m231c_startup_cold_postcheck()
