# -*- coding: utf-8 -*-
"""★493.242：冷热分叉 A（主库更新则刷新）+ B（主库升 L2/L3 则剔除）。"""
import json
import os
import threading
import time

import pyarrow as pa
import pyarrow.parquet as pq

from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _cold_row(nid, value, ck, level="L1", ts=1.0):
    return ({"node_id": nid, "value": json.dumps(value), "checksum": ck,
             "evol_level": level, "importance": "C", "version": 1,
             "updated_at": ts}, "/tmp/a.parquet", 0, 0)


def _main_row(nid, value, ck, level="L1", ts=2.0):
    return {"node_id": nid, "value": value, "checksum": ck,
            "evol_level": level, "importance": "A", "version": 2,
            "updated_at": ts, "space_path": "/自我理解"}


def _pool(tmp_path):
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


def _write_cold(tmp_path, rows):
    d = tmp_path / "cold"
    d.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), d / "p0.parquet")


def _cold_file_rows(p):
    f = os.path.join(p._cold_dir, os.listdir(p._cold_dir)[0])
    return {r["node_id"]: r for r in pq.read_table(f).to_pylist()}


def test_promoted_cold_row_dropped(tmp_path):
    """B：主库已 L2 → 冷行剔除；索引无该 id、冷独有仍在、postcheck 通过。"""
    _write_main(tmp_path, [
        {"node_id": "node:p", "value": "new", "checksum": "newck",
         "importance": "A", "version": 2, "updated_at": 2.0}], level="L2")
    _write_cold(tmp_path, [
        {"node_id": "node:p", "value": json.dumps("old"), "checksum": "oldck",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0},
        {"node_id": "node:c", "value": json.dumps("cold"), "checksum": "ckc",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0}])
    (tmp_path / "cold.index.json").write_text("{}", encoding="utf-8")
    (tmp_path / "cold.tombstone.json").write_text("{}", encoding="utf-8")
    p = _pool(tmp_path)
    seen = []
    _orig = p._rebuild_cold_index

    def _spy(*a, **k):
        _orig(*a, **k)
        seen.append(int(getattr(p, "_m242_last_promoted", 0) or 0))

    p._rebuild_cold_index = _spy
    p.load_batch_lazy([])
    assert 1 in seen
    assert "node:p" not in p._cold_index
    assert "node:c" in p._cold_index
    assert set(_cold_file_rows(p)) == {"node:c"}
    p._m231c_startup_cold_postcheck()


def test_refreshed_from_main_when_newer(tmp_path):
    """A：主库 updated_at 更新 → 冷行按主库刷新（json.dumps、checksum 对齐）。"""
    p = PulseNodePool.__new__(PulseNodePool)
    rows = [_cold_row("node:r", "old", "oldck", ts=1.0)]
    main_rows = {"node:r": _main_row("node:r", "new", "newck", level="L1", ts=2.0)}
    sel, conf, stat = p._cold_select_rows(
        rows, {"node:r": "newck"}, set(), main_rows=main_rows)
    assert conf == []
    assert stat["refreshed"] == 1
    assert stat["healed"] == 0
    assert sel["node:r"][0]["value"] == json.dumps("new", ensure_ascii=False)
    assert sel["node:r"][0]["checksum"] == "newck"


def test_older_main_still_fail_closed(tmp_path):
    """A 不放宽：主库 updated_at 更旧 → 仍 missing_current。"""
    p = PulseNodePool.__new__(PulseNodePool)
    rows = [_cold_row("node:o", "old", "oldck", ts=5.0)]
    main_rows = {"node:o": _main_row("node:o", "new", "newck", level="L1", ts=1.0)}
    sel, conf, stat = p._cold_select_rows(
        rows, {"node:o": "newck"}, set(), main_rows=main_rows)
    assert stat["refreshed"] == 0
    assert conf and conf[0]["type"] == "missing_current"


def test_cold_only_untouched(tmp_path):
    """冷独有行不受 A/B 影响。"""
    p = PulseNodePool.__new__(PulseNodePool)
    rows = [_cold_row("node:only", "v", "ckonly")]
    sel, conf, stat = p._cold_select_rows(rows, {}, set(), main_rows={})
    assert conf == []
    assert "node:only" in sel
    assert stat["promoted_dropped"] == 0
    assert stat["refreshed"] == 0


def test_startup_sync_triggers_on_refresh(tmp_path):
    """R3：healed=0 / files=1 但 refreshed>0 → 启动同步仍压缩并写回。"""
    _write_main(tmp_path, [
        {"node_id": "node:r", "value": "new", "checksum": "newck",
         "importance": "C", "version": 2, "updated_at": 2.0}], level="L1")
    _write_cold(tmp_path, [
        {"node_id": "node:r", "value": json.dumps("old"), "checksum": "oldck",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0}])
    (tmp_path / "cold.index.json").write_text("{}", encoding="utf-8")
    (tmp_path / "cold.tombstone.json").write_text("{}", encoding="utf-8")
    p = _pool(tmp_path)
    seen = []
    _orig = p._rebuild_cold_index

    def _spy(*a, **k):
        _orig(*a, **k)
        seen.append(int(getattr(p, "_m242_last_refreshed", 0) or 0))

    p._rebuild_cold_index = _spy
    p.load_batch_lazy([])
    assert 1 in seen
    row = _cold_file_rows(p)["node:r"]
    assert row["checksum"] == "newck"
    assert row["value"] == json.dumps("new", ensure_ascii=False)
    assert "node:r" in p._cold_index
    p._m231c_startup_cold_postcheck()
