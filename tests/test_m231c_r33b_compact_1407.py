# -*- coding: utf-8 -*-
"""★493.231C r3.3b：冷存压缩 fail-closed / 墓碑保留 / 1407 大样本 / 后置校验。"""
import json
import os
import threading

import pyarrow as pa
import pyarrow.parquet as pq

import nucleus.mnemosyne.PulseNodePool as pool_mod
from nucleus.mnemosyne.PulseNodePool import PulseNodePool

pool_mod.COLD_COMPACT_MIN_FILES = 1


def _write_main(tmp, cks):
    d = os.path.join(str(tmp), "parquet", "evol_level=L1")
    os.makedirs(d, exist_ok=True)
    pq.write_table(pa.table({"node_id": list(cks), "checksum": list(cks.values()),
                             "evol_level": ["L1"] * len(cks)}),
                   os.path.join(d, "part.parquet"))


def _pool(tmp, tomb):
    p = PulseNodePool.__new__(PulseNodePool)
    p._cold_dir = os.path.join(str(tmp), "cold")
    p._cold_storage_enabled = True
    p._cold_compacting = False
    p._cold_compact_fail_streak = 0
    p._m81_cold_cfg = lambda n, d=None: d
    p._m208_tomb = dict(tomb)
    p._m208_tomb_loaded = True
    p._cold_index = {}
    p._cold_index_loaded = True
    p._cold_index_stale = False
    p._cold_buffer_lock = threading.RLock()
    return p


def _rows(n, ck, val="v", updated=1.0, ver=1):
    return [{"node_id": n, "checksum": ck, "value": val, "updated_at": updated,
             "version": ver, "evol_level": "L1"}]


def _write_cold(tmp, files):
    d = os.path.join(str(tmp), "cold")
    os.makedirs(d, exist_ok=True)
    for name, rows in files.items():
        pq.write_table(pa.Table.from_pylist(rows), os.path.join(d, name))


def _tomb_file(tmp, ids):
    with open(os.path.join(str(tmp), "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({i: {"ts": 1.0, "reason": "m198_purge"} for i in ids}, f)


def test_1_compact_aborts_on_unreadable_cold_file(tmp_path):
    cks = {"node:a": "ca", "node:b": "cb"}
    _write_main(tmp_path, cks)
    _write_cold(tmp_path, {"a.parquet": _rows("node:a", "ca"),
                           "bad.parquet": _rows("node:b", "cb")})
    with open(os.path.join(str(tmp_path), "cold", "bad.parquet"), "wb") as f:
        f.write(b"not a parquet")
    _tomb_file(tmp_path, [])
    p = _pool(tmp_path, {})
    out = p.compact_cold_storage()
    assert out["success"] is False and out["reason"] == "cold_read_incomplete"
    assert os.path.isdir(os.path.join(str(tmp_path), "cold"))
    assert not os.path.exists(os.path.join(str(tmp_path), "cold.compact_tmp"))


def test_2_compact_retains_tombstone_rows(tmp_path):
    cks = {"node:a": "ca", "node:t": "ct"}
    _write_main(tmp_path, cks)
    _write_cold(tmp_path, {"a.parquet": _rows("node:a", "ca") + _rows("node:t", "ct")})
    _tomb_file(tmp_path, ["node:t"])
    p = _pool(tmp_path, {"node:t": {"ts": 1.0, "reason": "m198_purge"}})
    out = p.compact_cold_storage()
    assert out["success"] is True, out
    assert out["node_count"] == 2 and out["tombstone_retained"] == 1
    assert len(p._cold_index) == 1 and "node:t" not in p._cold_index


def test_3_rebuild_excludes_tombstone(tmp_path):
    cks = {"node:a": "ca", "node:t": "ct"}
    _write_main(tmp_path, cks)
    _write_cold(tmp_path, {"a.parquet": _rows("node:a", "ca") + _rows("node:t", "ct")})
    _tomb_file(tmp_path, ["node:t"])
    p = _pool(tmp_path, {"node:t": {"ts": 1.0, "reason": "m198_purge"}})
    p._rebuild_cold_index()
    assert "node:t" not in p._cold_index and "node:a" in p._cold_index


def _fixture_1407(tmp_path):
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
    _write_main(tmp_path, cks)
    _write_cold(tmp_path, {"z_old.parquet": f1, "a_new.parquet": f2})
    _tomb_file(tmp_path, [])
    return cks


def test_4_compact_1407_fixture_counts(tmp_path):
    _fixture_1407(tmp_path)
    p = _pool(tmp_path, {})
    out = p.compact_cold_storage()
    assert out["success"] is True, out
    assert out["before_rows"] == 1407
    assert out["node_count"] == 705
    assert out["stale_dropped"] == 200
    assert out["duplicate_dropped"] == 702
    assert out["conflicts"] == 0
    assert len(p._cold_index) == 705


def test_5_compact_1407_idempotent(tmp_path):
    _fixture_1407(tmp_path)
    p = _pool(tmp_path, {})
    a = p.compact_cold_storage()
    b = p.compact_cold_storage()
    assert b["success"] is True and b["node_count"] == a["node_count"]
    assert b["stale_dropped"] == 0 and b["conflicts"] == 0


def test_6_post_rebuild_check_failure(tmp_path):
    cks = {"node:a": "ca"}
    _write_main(tmp_path, cks)
    _write_cold(tmp_path, {"a.parquet": _rows("node:a", "ca")})
    _tomb_file(tmp_path, [])
    p = _pool(tmp_path, {})

    def _bad_rebuild(*a, **k):
        p._cold_index_stale = True
    p._rebuild_cold_index = _bad_rebuild
    out = p.compact_cold_storage()
    assert out["success"] is False and out["reason"] == "post_rebuild_check_failed"
    assert p._cold_compacting is False


def test_7_consume_auth_marks_consumed(tmp_path):
    import nucleus.mnemosyne.PulseSnapshot as PSMOD
    from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot
    PSMOD._snapshot_path_whitelist_enabled = lambda: False
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": "node:a"}, {"node_id": "node:b"}]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s._log = lambda *a, **k: None
    s._m231c_l1_guard_ids = {"node:a", "node:b"}
    s._m231c_auth_nonce = "N"
    now = 1e9
    auth = {"version": 1, "nonce": "N", "created_at": now, "expires_at": now + 999,
            "base_l1": 2, "expected_l1": 1, "deleted_ids": ["node:b"],
            "reason": "m198_purge", "consumed_at": None}
    ap = s._m231c_auth_path()
    with open(ap, "w", encoding="utf-8") as f:
        json.dump(auth, f)
    s._m231c_consume_auth({"node:a"})
    a2 = json.load(open(ap, encoding="utf-8"))
    assert a2["consumed_at"] is not None
    assert s._m231c_l1_guard_ids == {"node:a"}


def test_8_save_l1_failure_does_not_consume_auth(tmp_path):
    import nucleus.mnemosyne.PulseSnapshot as PSMOD
    from nucleus.mnemosyne.PulseNode import PulseNode
    from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot
    PSMOD._snapshot_path_whitelist_enabled = lambda: False
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": "node:a"}, {"node_id": "node:b"}]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s._log = lambda *a, **k: None
    s._m231c_l1_guard_ids = {"node:a", "node:b"}
    s._m231c_auth_nonce = "N"
    now = 1e9
    auth = {"version": 1, "nonce": "N", "created_at": now, "expires_at": now + 999,
            "base_l1": 2, "expected_l1": 1, "deleted_ids": ["node:b"],
            "reason": "m198_purge", "consumed_at": None}
    ap = s._m231c_auth_path()
    with open(ap, "w", encoding="utf-8") as f:
        json.dump(auth, f)
    with open(os.path.join(str(tmp_path), "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({"node:b": {"ts": now, "reason": "m198_purge"}}, f)
    n = PulseNode(value="v", keywords=["k"], evol_level="L1")
    n.node_id = "node:a"

    class _P:
        def get_all_including_evicted(self):
            return [n]
        def get_all(self):
            return [n]
    s.node_pool = _P()
    s.save_l1 = lambda: False
    s._last_saved_checksum = ""
    s._last_write_time = 0.0
    assert s._save_locked() is False
    a2 = json.load(open(ap, encoding="utf-8"))
    assert a2["consumed_at"] is None
