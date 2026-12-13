# -*- coding: utf-8 -*-
"""★493.231C r3.3c：load_batch_lazy 冷盘去重 + 启动不变量门禁。"""
import json
import os
import threading
import time

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import nucleus.mnemosyne.PulseNodePool as pool_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool

pool_mod.COLD_COMPACT_MIN_FILES = 1


def _write_main(tmp, cks):
    d = os.path.join(str(tmp), "parquet", "evol_level=L1")
    os.makedirs(d, exist_ok=True)
    pq.write_table(pa.table({"node_id": list(cks), "checksum": list(cks.values()),
                             "evol_level": ["L1"] * len(cks)}),
                   os.path.join(d, "part.parquet"))


def _pool(tmp, tomb=None):
    p = PulseNodePool.__new__(PulseNodePool)
    p._cold_dir = os.path.join(str(tmp), "cold")
    p._cold_storage_enabled = True
    p._cold_compacting = False
    p._cold_compact_fail_streak = 0
    p._m81_cold_cfg = lambda n, d=None: d
    p._m208_tomb = dict(tomb or {})
    p._m208_tomb_loaded = True
    p._cold_index = {}
    p._cold_index_loaded = True
    p._cold_index_stale = False
    p._cold_buffer_lock = threading.RLock()
    p._lock = threading.RLock()
    p._hot, p._warm, p._cold = {}, {}, {}
    p._cold_evicted = set()
    p._cold_write_buffer = []
    p._level_index = {"L1": set()}
    p._path_index = {}
    p._total_added = 0
    p._access_count = {}
    p._cache_stats = {"warm_hits": 0, "warm_misses": 0}
    p._index_store = None
    p._resonance_engine = None
    p._determine_pool = lambda node: p._cold
    p._write_cold_node_to_disk = lambda node: True
    p._enforce_capacity = lambda: None
    p._update_index_on_add = lambda node: None
    p._log = lambda *a, **k: None
    p._m231c_startup_cold_ready = threading.Event()
    p._m231c_startup_cold_ready.set()
    p._cold_buf_lock = lambda: threading.RLock()
    p._cold_write_buffer = []
    p._cold_last_flush_time = time.time()
    p._cold_write_count = 0
    p._cold_last_check_ts = 0.0
    p._cold_node_to_row = lambda node: {
        "node_id": node.node_id, "checksum": node.checksum, "value": node.value,
        "evol_level": "L1", "keywords": [], "space_path": "/x", "importance": "C",
        "abstraction": 0.0, "created_at": 0.0, "last_activated": 0.0,
        "activation_count": 0, "state": "active", "source_organ": "t",
        "trigger_reason": "", "frequency_signature": 0.0, "linked_nodes": [],
        "semantic_relations": [], "hebbian_weight": 0.0, "cooccurrence_count": 0,
        "version": 1, "updated_at": 0.0, "instinct": False, "instinct_at": 0.0,
        "instinct_active_times": 0, "instinct_last_use": 0.0, "ephemeral": False,
        "view_mode": "OUTER_VIEW", "trust_score": 50.0, "quality_flag": "clean"}
    p._cold_row_schema = lambda: None
    p._m343_mark_flushed = lambda n: None
    p.maybe_compact_cold_storage = lambda max_files=None: {"triggered": False}
    return p


def _tbl(rows):
    """pyarrow 新版无 Table.from_pylist（本机实测缺失）⇒ 列式等价构造。"""
    _cols = {k: [r.get(k) for r in rows] for k in rows[0]}
    return pa.table(_cols)


def _write_cold(tmp, rows):
    d = os.path.join(str(tmp), "cold")
    os.makedirs(d, exist_ok=True)
    # ★493.333：pyarrow 新版无 Table.from_pylist（本机实测缺失）⇒ 用列式等价构造
    _cols = {k: [r.get(k) for r in rows] for k in rows[0]}
    pq.write_table(pa.table(_cols), os.path.join(d, "p0.parquet"))


def _tomb(tmp, ids):
    with open(os.path.join(str(tmp), "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({i: {"ts": 1.0, "reason": "m198_purge"} for i in ids}, f)


def _node(nid, ck):
    n = PulseNode(value="v", keywords=["k"], evol_level="L1")
    n.node_id = nid
    n.checksum = ck
    return n


def _small(tmp, tomb_ids):
    cks = {"node:a": "ca", "node:b": "cb", "node:t": "ct"}
    _write_main(tmp, cks)
    rows = [{"node_id": "node:a", "checksum": "ca", "value": "v", "evol_level": "L1"},
            {"node_id": "node:b", "checksum": "cb", "value": "v", "evol_level": "L1"},
            {"node_id": "node:t", "checksum": "ct", "value": "v", "evol_level": "L1"}]
    _write_cold(tmp, rows)
    _tomb(tmp, tomb_ids)
    return cks


def test_1_lazy_skips_existing(tmp_path):
    cks = _small(tmp_path, ["node:t"])
    p = _pool(tmp_path, {"node:t": {"ts": 1.0, "reason": "m198_purge"}})
    out = p.compact_cold_storage()
    assert out["success"] is True
    st = p.load_batch_lazy([_node("node:a", cks["node:a"]), _node("node:b", cks["node:b"])])
    assert st["skipped_existing"] == 2 and st["written_missing"] == 0
    assert p.count_cold_parquet_files() == 1


def test_2_lazy_skips_tombstone(tmp_path):
    _small(tmp_path, ["node:t"])
    p = _pool(tmp_path, {"node:t": {"ts": 1.0, "reason": "m198_purge"}})
    p.compact_cold_storage()
    st = p.load_batch_lazy([_node("node:t", "ct")])
    assert st["skipped_tombstone"] == 1 and st["written_missing"] == 0
    assert "node:t" not in p._cold_index


def test_3_lazy_writes_missing(tmp_path):
    cks = _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p.compact_cold_storage()

    _write_main(tmp_path, {**cks, "node:new": "cn"})
    p._write_cold_node_to_disk = PulseNodePool._write_cold_node_to_disk.__get__(p)
    st = p.load_batch_lazy([_node("node:new", "cn")])
    assert st["written_missing"] == 1
    assert "node:new" in p._cold_evicted
    assert p._cold_write_buffer == []
    assert p.count_cold_parquet_files() == 1
    _rows, _sk = p._cold_rows_with_files()
    _hit = {r["node_id"]: r["checksum"] for r, f, rg, i in _rows}
    assert _hit["node:new"] == "cn"
    assert "node:new" in p._cold_index


def test_4_lazy_stale_fails_closed(tmp_path):
    _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p.compact_cold_storage()
    try:
        p.load_batch_lazy([_node("node:a", "WRONG")])
        assert False, "应抛 cold_disk_stale"
    except RuntimeError as e:
        assert "cold_disk_stale" in str(e)


def test_5b_postcheck_tombstone_stale_row_not_fatal(tmp_path):
    """★493.333：stale 行恰好是墓碑行时，postcheck 不得 fail-closed。

    构造：主库 node:a 已更新为 ca_new；冷盘仍是墓碑保留的 ca_old；
    tombstone 登记 node:a；索引只含活节点 node:b。
    """
    _write_main(tmp_path, {"node:a": "ca_new", "node:b": "cb"})
    _write_cold(tmp_path, [
        {"node_id": "node:a", "checksum": "ca_old", "value": "v", "evol_level": "L1"},
        {"node_id": "node:b", "checksum": "cb", "value": "v", "evol_level": "L1"},
    ])
    _tomb(tmp_path, ["node:a"])
    p = _pool(tmp_path, {"node:a": {"ts": 1.0, "reason": "m198_purge"}})
    p._cold_index = {"node:b": {"file": "p0.parquet", "rg": 0, "offset": 1, "level": "L1"}}
    p._m231c_startup_cold_postcheck()  # 不得抛 startup_cold_postcheck_failed


def test_5_postcheck_detects_duplicate(tmp_path):
    _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p.compact_cold_storage()
    # 人为追加重复行
    d = os.path.join(str(tmp_path), "cold")
    rows = [{"node_id": "node:a", "checksum": "ca", "value": "v", "evol_level": "L1"}]
    pq.write_table(_tbl(rows), os.path.join(d, "dup.parquet"))
    try:
        p._m231c_startup_cold_postcheck()
        assert False, "应抛 postcheck"
    except RuntimeError as e:
        assert "startup_cold_postcheck_failed" in str(e)


def test_6_full_705_idempotent(tmp_path):
    cks = {}
    f1, f2 = [], []
    for i in range(200):
        nid = f"node:s{i}"
        cks[nid] = f"cur{i}"
        f1.append({"node_id": nid, "checksum": f"old{i}", "value": "旧", "updated_at": 9.0,
                   "version": 9, "evol_level": "L1"})
        f2.append({"node_id": nid, "checksum": f"cur{i}", "value": "当前", "updated_at": 1.0,
                   "version": 1, "evol_level": "L1"})
    for i in range(502):
        nid = f"node:d{i}"
        cks[nid] = f"dc{i}"
        r = {"node_id": nid, "checksum": f"dc{i}", "value": "同", "updated_at": 1.0,
             "version": 1, "evol_level": "L1"}
        f1.append(dict(r))
        f2.append(dict(r))
    for i in range(3):
        nid = f"node:u{i}"
        cks[nid] = f"uc{i}"
        f1.append({"node_id": nid, "checksum": f"uc{i}", "value": "单", "updated_at": 1.0,
                   "version": 1, "evol_level": "L1"})
    _tomb_ids = [f"node:d{i}" for i in range(502 - 6, 502)]
    _write_main(tmp_path, cks)
    d = os.path.join(str(tmp_path), "cold")
    os.makedirs(d, exist_ok=True)
    pq.write_table(_tbl(f1), os.path.join(d, "z_old.parquet"))
    pq.write_table(_tbl(f2), os.path.join(d, "a_new.parquet"))
    _tomb(tmp_path, _tomb_ids)
    p = _pool(tmp_path, {i: {"ts": 1.0, "reason": "m198_purge"} for i in _tomb_ids})
    out = p.compact_cold_storage()
    assert out["success"] is True and out["node_count"] == 705
    assert out["tombstone_retained"] == 6
    assert len(p._cold_index) == 699
    nodes = [_node(k, cks[k]) for k in cks]
    st = p.load_batch_lazy(nodes)
    assert st["skipped_existing"] == 699
    assert st["skipped_tombstone"] == 6
    assert st["written_missing"] == 0
    st2 = p.load_batch_lazy(nodes)
    assert st2["written_missing"] == 0
    assert p.count_cold_parquet_files() == 1
    p._m231c_startup_cold_postcheck()


def _fixture_1407_tomb(tmp):
    cks = {}
    f1, f2 = [], []
    for i in range(200):
        nid = f"node:s{i}"; cks[nid] = f"cur{i}"
        f1.append({"node_id": nid, "checksum": f"old{i}", "value": "旧", "updated_at": 9.0,
                   "version": 9, "evol_level": "L1"})
        f2.append({"node_id": nid, "checksum": f"cur{i}", "value": "当前", "updated_at": 1.0,
                   "version": 1, "evol_level": "L1"})
    for i in range(502):
        nid = f"node:d{i}"; cks[nid] = f"dc{i}"
        r = {"node_id": nid, "checksum": f"dc{i}", "value": "同", "updated_at": 1.0,
             "version": 1, "evol_level": "L1"}
        f1.append(dict(r)); f2.append(dict(r))
    for i in range(3):
        nid = f"node:u{i}"; cks[nid] = f"uc{i}"
        f1.append({"node_id": nid, "checksum": f"uc{i}", "value": "单", "updated_at": 1.0,
                   "version": 1, "evol_level": "L1"})
    tomb = [f"node:d{i}" for i in range(502 - 6, 502)]
    _write_main(tmp, cks)
    d = os.path.join(str(tmp), "cold"); os.makedirs(d, exist_ok=True)
    for j, part in enumerate([f1[:200], f1[200:600], f1[600:], f2[:500], f2[500:]]):
        pq.write_table(_tbl(part), os.path.join(d, f"p{j}.parquet"))
    _tomb(tmp, tomb)
    return cks, tomb


def test_7_startup_compaction_wait_blocks_lazy(tmp_path):
    cks, tomb = _fixture_1407_tomb(tmp_path)
    p = _pool(tmp_path, {i: {"ts": 1.0, "reason": "m198_purge"} for i in tomb})
    p._m231c_startup_cold_ready.clear()
    _started = threading.Event()
    _count = {"n": 0}
    _orig = p.compact_cold_storage

    def _run():
        _started.set()
        _count["n"] += 1
        _r = _orig()
        p._cold_compacting = False
        p._m231c_startup_cold_ready.set()
    _t = threading.Thread(target=_run)
    _t.start()
    _started.wait(timeout=5)
    _nodes = [_node(k, cks[k]) for k in cks if k not in tomb]
    _nodes += [_node(k, cks[k]) for k in tomb]
    st = p.load_batch_lazy(_nodes)
    _t.join()
    assert _count["n"] == 1
    assert st["skipped_existing"] == 699 and st["written_missing"] == 0
    assert p.count_cold_parquet_files() == 1
    assert len(p._cold_index) == 699
    p._m231c_startup_cold_postcheck()


def test_8b_second_restart_without_manual_ensure(tmp_path):
    cks, tomb = _fixture_1407_tomb(tmp_path)
    p1 = _pool(tmp_path, {i: {"ts": 1.0, "reason": "m198_purge"} for i in tomb})
    p1._m231c_startup_cold_ready.set()
    p1.compact_cold_storage()
    _nodes = [_node(k, cks[k]) for k in cks]
    p1.load_batch_lazy(_nodes)
    assert p1.count_cold_parquet_files() == 1
    p2 = _pool(tmp_path, {i: {"ts": 1.0, "reason": "m198_purge"} for i in tomb})
    p2._cold_index = {}
    p2._cold_index_loaded = False
    st = p2.load_batch_lazy(_nodes)
    assert st["skipped_existing"] == 699
    assert st["skipped_tombstone"] == 6
    assert st["written_missing"] == 0
    assert p2.count_cold_parquet_files() == 1
    assert p2._cold_index_loaded is True
    assert len(p2._cold_index) == 699
    p2._m231c_startup_cold_postcheck()


def test_8_second_restart_idempotent(tmp_path):
    cks, tomb = _fixture_1407_tomb(tmp_path)
    p1 = _pool(tmp_path, {i: {"ts": 1.0, "reason": "m198_purge"} for i in tomb})
    p1._m231c_startup_cold_ready.set()
    p1.compact_cold_storage()
    _nodes = [_node(k, cks[k]) for k in cks]
    p1.load_batch_lazy(_nodes)
    assert p1.count_cold_parquet_files() == 1
    p2 = _pool(tmp_path, {i: {"ts": 1.0, "reason": "m198_purge"} for i in tomb})
    p2._cold_index = {}
    p2._cold_index_loaded = False
    p2._ensure_cold_index()
    st = p2.load_batch_lazy(_nodes)
    assert st["skipped_existing"] == 699 and st["skipped_tombstone"] == 6
    assert st["written_missing"] == 0
    assert p2.count_cold_parquet_files() == 1
    assert len(p2._cold_index) == 699


def test_9_missing_flush_failure_fails_closed(tmp_path):
    cks = _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p.compact_cold_storage()
    p._write_cold_node_to_disk = PulseNodePool._write_cold_node_to_disk.__get__(p)

    def _boom(nodes):
        raise RuntimeError("flush_fail")
    p._flush_cold_buffer_nodes = _boom
    try:
        p.load_batch_lazy([_node("node:new2", "cn2")])
        assert False, "应抛 cold_missing_flush_failed"
    except RuntimeError as e:
        assert "cold_missing_flush_failed" in str(e)


def test_10_startup_wait_timeout(tmp_path, monkeypatch):
    cks = _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p._m231c_startup_cold_ready.clear()
    monkeypatch.setattr(p._m231c_startup_cold_ready, "wait", lambda timeout=None: False)
    try:
        p.load_batch_lazy([_node("node:a", cks["node:a"])])
        assert False, "应抛 startup_cold_wait_timeout"
    except RuntimeError as e:
        assert "startup_cold_wait_timeout" in str(e)


def test_11_missing_post_compaction_and_buffer_empty(tmp_path):
    cks = _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p.compact_cold_storage()
    _write_main(tmp_path, {**cks, "node:new3": "cn3"})
    p._write_cold_node_to_disk = PulseNodePool._write_cold_node_to_disk.__get__(p)
    st = p.load_batch_lazy([_node("node:new3", "cn3")])
    assert st["written_missing"] == 1
    assert p._cold_write_buffer == []
    assert p.count_cold_parquet_files() == 1
    assert "node:new3" in p._cold_index
    rows, _ = p._cold_rows_with_files()
    assert any(r["node_id"] == "node:new3" and r["checksum"] == "cn3" for r, f, g, i in rows)


def test_12_rebuild_preserves_metadata_and_blocks_orphan(tmp_path):
    cks = {"node:a": "ca", "node:new": "cn"}
    _write_main(tmp_path, cks)
    rows = [{"node_id": "node:a", "checksum": "ca", "value": "v", "evol_level": "L1"},
            {"node_id": "node:orphan", "checksum": "co", "value": "o", "evol_level": "L1"},
            {"node_id": "node:new", "checksum": "cn", "value": "n", "evol_level": "L1"}]
    _write_cold(tmp_path, rows)
    _tomb(tmp_path, [])
    p = _pool(tmp_path, {})
    p._cold_index = {"node:a": {"file": "p0.parquet", "rg": 0, "offset": 0, "level": "L1",
                                "evicted": True, "state": "dormant", "reload": "x",
                                "evict_ts": 1.0, "evict_path": "cold_pool"}}
    p._rebuild_cold_index(allow_ids={"node:a", "node:new"})
    assert "node:orphan" not in p._cold_index
    assert set(p._cold_index) == {"node:a", "node:new"}
    _a = p._cold_index["node:a"]
    assert _a.get("evicted") is True and _a.get("state") == "dormant" and _a.get("reload") == "x"


def test_13_startup_compaction_failure_flag_blocks_lazy(tmp_path):
    cks = _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p._m231c_startup_cold_error = "startup_cold_compaction_failed:boom"
    try:
        p.load_batch_lazy([_node("node:a", cks["node:a"])])
        assert False, "应抛 startup_cold_compaction_failed"
    except RuntimeError as e:
        assert "startup_cold_compaction_failed" in str(e)


def test_14_rebuild_failure_fail_closed_no_evicted(tmp_path):
    cks = _small(tmp_path, [])
    p = _pool(tmp_path, {})
    p.compact_cold_storage()
    p._write_cold_node_to_disk = PulseNodePool._write_cold_node_to_disk.__get__(p)
    p._rebuild_cold_index = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("rebuild_fail"))
    try:
        p.load_batch_lazy([_node("node:new4", "cn4")])
        assert False, "应抛 cold_missing_flush_failed"
    except RuntimeError as e:
        assert "cold_missing_flush_failed" in str(e)
    assert "node:new4" not in p._cold_evicted


def test_15_reverse_file_order_still_main_checksum(tmp_path):
    cks = {"node:x": "cx"}
    _write_main(tmp_path, cks)
    rows_old = [{"node_id": "node:x", "checksum": "old", "value": "旧",
                 "updated_at": 9.0, "version": 9, "evol_level": "L1"}]
    rows_new = [{"node_id": "node:x", "checksum": "cx", "value": "新",
                 "updated_at": 1.0, "version": 1, "evol_level": "L1"}]
    d = os.path.join(str(tmp_path), "cold"); os.makedirs(d, exist_ok=True)
    pq.write_table(_tbl(rows_new), os.path.join(d, "a_new.parquet"))
    pq.write_table(_tbl(rows_old), os.path.join(d, "z_old.parquet"))
    p = _pool(tmp_path, {})
    sel, conf, st = p._cold_select_rows(p._cold_rows_with_files()[0], cks, set())
    assert sel["node:x"][0]["checksum"] == "cx"


def test_12b_full_chain_orphan_fail_closed(tmp_path):
    cks = {"node:a": "ca", "node:new": "cn"}
    _write_main(tmp_path, cks)
    rows = [{"node_id": "node:a", "checksum": "ca", "value": "v", "evol_level": "L1"},
            {"node_id": "node:orphan", "checksum": "co", "value": "o", "evol_level": "L1"}]
    _write_cold(tmp_path, rows)
    _tomb(tmp_path, [])
    p = _pool(tmp_path, {})
    p._cold_index = {"node:a": {"file": "p0.parquet", "rg": 0, "offset": 0, "level": "L1",
                                "evicted": True, "state": "dormant", "reload": "x",
                                "evict_ts": 1.0, "evict_path": "cold_pool"}}
    p._write_cold_node_to_disk = PulseNodePool._write_cold_node_to_disk.__get__(p)
    with pytest.raises(RuntimeError) as _ei:
        p.load_batch_lazy([_node("node:new", "cn")])
    _msg = str(_ei.value)
    assert any(x in _msg for x in ("cold_index_ownership_failed",
                                   "compact_postcheck_failed",
                                   "cold_missing_flush_failed")), _msg
    assert "node:new" not in p._cold_evicted


def test_13b_main_gate_helper(tmp_path, monkeypatch):
    p = _pool(tmp_path, {})
    p._m231c_startup_cold_ready.clear()
    monkeypatch.setattr(p._m231c_startup_cold_ready, "wait", lambda timeout=None: False)
    try:
        p._m231c_startup_cold_gate_or_raise()
        assert False, "应抛 startup_cold_wait_timeout"
    except RuntimeError as e:
        assert "startup_cold_wait_timeout" in str(e)
    p._m231c_startup_cold_ready = threading.Event()
    p._m231c_startup_cold_ready.set()
    p._m231c_startup_cold_error = "startup_cold_compaction_failed:x"
    try:
        p._m231c_startup_cold_gate_or_raise()
        assert False, "应抛 startup_cold_compaction_failed"
    except RuntimeError as e:
        assert "startup_cold_compaction_failed" in str(e)


def _base_705(tmp):
    cks, tomb = _fixture_1407_tomb(tmp)
    p = _pool(tmp, {i: {"ts": 1.0, "reason": "m198_purge"} for i in tomb})
    p._m231c_startup_cold_ready.set()
    out = p.compact_cold_storage()
    assert out["success"] is True and len(p._cold_index) == 699
    return cks, tomb, p


def test_compact_new_main_rows_indexed(tmp_path):
    cks, tomb, p = _base_705(tmp_path)
    new = {f"node:new{i}": f"cn{i}" for i in range(3)}
    _write_main(tmp_path, {**cks, **new})
    d = os.path.join(str(tmp_path), "cold")
    pq.write_table(_tbl(
        [{"node_id": k, "checksum": v, "value": "新", "updated_at": 1.0,
          "version": 1, "evol_level": "L1"} for k, v in new.items()]),
        os.path.join(d, "new_rows.parquet"))
    assert p.count_cold_parquet_files() == 2
    out = p.compact_cold_storage()
    assert out["success"] is True, out
    assert out.get("reason") != "post_rebuild_check_failed"
    assert p.count_cold_parquet_files() == 1
    assert len(p._cold_index) == 702
    assert set(new) <= set(p._cold_index)
    assert p._cold_index_stale is False


def test_compact_orphan_still_excluded(tmp_path):
    cks, tomb, p = _base_705(tmp_path)
    new = {"node:new0": "cn0"}
    _write_main(tmp_path, {**cks, **new})
    d = os.path.join(str(tmp_path), "cold")
    pq.write_table(_tbl(
        [{"node_id": "node:new0", "checksum": "cn0", "value": "新", "updated_at": 1.0,
          "version": 1, "evol_level": "L1"},
         {"node_id": "node:orphan", "checksum": "co", "value": "o", "updated_at": 1.0,
          "version": 1, "evol_level": "L1"}]),
        os.path.join(d, "new_rows.parquet"))
    out = p.compact_cold_storage()
    if not out["success"]:
        assert out.get("reason") == "post_rebuild_check_failed", out
    else:
        assert "node:orphan" not in p._cold_index
        _disk = {r["node_id"] for r, f, g, i in p._cold_rows_with_files()[0]}
        assert set(p._cold_index) == _disk - set(tomb)
