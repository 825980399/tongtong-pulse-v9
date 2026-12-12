# -*- coding: utf-8 -*-
"""★493.231C r3.3：L1 授权缩容（四条件 + 单次消费）。"""
import json
import os
import time

import nucleus.mnemosyne.PulseSnapshot as PSMOD
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

PSMOD._snapshot_path_whitelist_enabled = lambda: False


class _Pool:
    def __init__(self, nodes):
        self.n = list(nodes)

    def get_all(self):
        return list(self.n)

    def get_all_including_evicted(self):
        return list(self.n)


def _l1(nid):
    n = PulseNode(value="v", keywords=["k"], evol_level="L1")
    n.node_id = nid
    return n


def _setup(tmp, guard, missing, auth_over=None, nonce="N1", tomb_ts=None):
    sp = os.path.join(tmp, "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in guard]}, f)
    s = PulseSnapshot(os.path.join(tmp, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(guard)
    s._m231c_auth_nonce = nonce
    now = time.time()
    a = {"version": 1, "nonce": nonce, "created_at": now,
         "expires_at": now + 180, "base_l1": len(guard),
         "expected_l1": len(guard) - len(missing),
         "deleted_ids": list(missing), "reason": "m198_purge", "consumed_at": None}
    if auth_over:
        a.update(auth_over)
    with open(os.path.join(tmp, "l1_shrink_authorization.json"), "w", encoding="utf-8") as f:
        json.dump(a, f)
    _ts = now if tomb_ts is None else tomb_ts
    with open(os.path.join(tmp, "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({i: {"ts": _ts, "reason": "m198_purge"} for i in missing}, f)
    return s


def test_1_legal_six_passes(tmp_path):
    guard = ["node:a", "node:b", "node:c", "node:d"]
    s = _setup(str(tmp_path), guard, ["node:c", "node:d"])
    ok, why = s._m231c_authorized_shrink({"node:c", "node:d"}, {"node:a", "node:b"})
    assert ok is True and why == ""


def test_2_extra_missing_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b", "node:c"], ["node:c"])
    ok, _ = s._m231c_authorized_shrink({"node:c", "node:x"}, {"node:a", "node:b"})
    assert ok is False


def test_3_auth_too_few_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b", "node:c", "node:d"], ["node:c"])
    ok, _ = s._m231c_authorized_shrink({"node:c", "node:d"}, {"node:a", "node:b"})
    assert ok is False


def test_4_reason_wrong_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"],
               auth_over={"reason": "manual"})
    ok, why = s._m231c_authorized_shrink({"node:b"}, {"node:a"})
    assert ok is False and why == "reason_not_allowed"


def test_5_expired_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"],
               auth_over={"expires_at": time.time() - 1})
    ok, why = s._m231c_authorized_shrink({"node:b"}, {"node:a"})
    assert ok is False and why == "expired"


def test_6_consumed_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"],
               auth_over={"consumed_at": time.time()})
    ok, why = s._m231c_authorized_shrink({"node:b"}, {"node:a"})
    assert ok is False and why == "consumed_or_bad"


def test_7_bad_json_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"])
    with open(os.path.join(tmp_path, "l1_shrink_authorization.json"), "w",
              encoding="utf-8") as f:
        f.write("{BAD JSON")
    ok, _ = s._m231c_authorized_shrink({"node:b"}, {"node:a"})
    assert ok is False


def test_8_save_l1_authorized_passes_without_consume(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"])
    s.node_pool = _Pool([_l1("node:a")])
    assert s.save_l1() is True
    _a = json.load(open(os.path.join(tmp_path, "l1_shrink_authorization.json"),
                        encoding="utf-8"))
    assert _a["consumed_at"] is None
    assert s._m231c_l1_guard_ids == {"node:a"}   # r4e：成功后重定基线


def test_9_no_auth_still_fails(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"])
    os.remove(os.path.join(tmp_path, "l1_shrink_authorization.json"))
    os.remove(os.path.join(tmp_path, "cold.tombstone.json"))
    s.node_pool = _Pool([_l1("node:a")])
    assert s.save_l1() is False


def test_10_traceable_tomb_consumes_auth_via_receipt(tmp_path):
    """493.317 刀2：295 刀6 起 traceable 也通过回执消费授权（不是 test_10 当年的语义）。"""
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"])
    s.node_pool = _Pool([_l1("node:a")])
    s._last_saved_checksum = ""
    s._last_write_time = 0.0
    s._use_parquet = False
    assert s.save(force_full=True) is True
    _a = json.load(open(os.path.join(tmp_path, "l1_shrink_authorization.json"),
                        encoding="utf-8"))
    assert _a["consumed_at"] is not None
    assert s._m231c_l1_guard_ids == {"node:a"}


def test_10b_traceable_is_not_unaccounted(tmp_path):
    """231C 设计本意：tomb 里登记、池里没有的可追溯缺失 ⇒ 不判 unacc、不阻断放行。"""
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"])
    s.node_pool = _Pool([_l1("node:a")])
    _p, _c, _t, _u = s._m231c_classify_missing({"node:b"})
    assert _u == set()
    assert _t == {"node:b"}


def _promo_setup(tmp, n_l1=12, n_promote=10):
    ids = [f"node:p{i}" for i in range(n_l1)]
    sp = os.path.join(tmp, "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(tmp, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    nodes = []
    for i, nid in enumerate(ids):
        lv = "L2" if i < n_promote else "L1"
        n = PulseNode(value="v", keywords=["k"], evol_level=lv)
        n.node_id = nid
        nodes.append(n)
    s.node_pool = _Pool(nodes)
    return s, ids


def test_save_l1_allows_promoted_nodes_without_auth(tmp_path):
    s, ids = _promo_setup(str(tmp_path))
    assert s.save_l1() is True
    assert any("L1守卫放行" in m for m in s.LOGS)
    assert not any("拒绝缩水" in m for m in s.LOGS)
    assert s._m231c_l1_guard_ids == set(ids[10:])


def test_save_l1_blocks_unaccounted_missing(tmp_path):
    ids = ["node:u0", "node:u1", "node:u2"]
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    s.node_pool = _Pool([_l1("node:u0"), _l1("node:u1")])
    assert s.save_l1() is False
    assert any("拒绝缩水" in m and "no_auth" in m for m in s.LOGS)


def test_save_l1_m198_auth_still_works_after_consumed(tmp_path):
    s = _setup(str(tmp_path), ["node:a", "node:b"], ["node:b"])
    s._m231c_consume_auth({"node:a"})
    s._m231c_l1_guard_ids = {"node:a"}
    n = _l1("node:a")
    n.evol_level = "L2"
    s.node_pool = _Pool([n])
    assert s.save_l1() is True
    s._m231c_l1_guard_ids = {"node:a", "node:b"}
    s.node_pool = _Pool([_l1("node:a")])
    _tomb = os.path.join(tmp_path, "cold.tombstone.json")
    if os.path.exists(_tomb):
        os.remove(_tomb)
    assert s.save_l1() is False


def test_save_main_allows_promoted_nodes_without_auth(tmp_path):
    s, ids = _promo_setup(str(tmp_path))
    s._last_saved_checksum = ""
    s._last_write_time = 0.0
    assert s.save(force_full=True) is True
    assert s._m231c_l1_guard_ids == set(ids[10:])


def test_save_l1_mixed_promotion_and_unaccounted_fails_closed(tmp_path):
    s, ids = _promo_setup(str(tmp_path), n_l1=12, n_promote=2)
    s.node_pool = _Pool(s.node_pool.n[:-1])   # 最后一条 L1 直接消失
    assert s.save_l1() is False


def _compact_setup(tmp, n=12, n_compact=10):
    ids = [f"node:c{i}" for i in range(n)]
    sp = os.path.join(tmp, "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(tmp, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    s.node_pool = _Pool([_l1(i) for i in ids[n_compact:]])
    with open(os.path.join(tmp, "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({i: {"ts": time.time(), "reason": "m198_purge"}
                   for i in ids[:n_compact]}, f)
    return s, ids


def test_save_l1_allows_liver_compacted_tombstone(tmp_path):
    s, ids = _compact_setup(str(tmp_path))
    s.note_l1_compacted(ids[:10])
    assert s.save_l1() is True
    assert any("[493.231C r4e-r3] L1守卫放行" in m for m in s.LOGS)
    assert not any("拒绝缩水" in m for m in s.LOGS)
    assert s._m231c_l1_guard_ids == set(ids[10:])


def test_save_l1_allows_traceable_tombstone_without_auth(tmp_path):
    s, ids = _compact_setup(str(tmp_path))
    assert s.save_l1() is True
    assert any("[493.231C r4e-r3] L1守卫放行" in m for m in s.LOGS)
    assert not any("拒绝缩水" in m for m in s.LOGS)


def test_save_main_allows_liver_compacted(tmp_path):
    s, ids = _compact_setup(str(tmp_path))
    s.note_l1_compacted(ids[:10])
    s._last_saved_checksum = ""
    s._last_write_time = 0.0
    assert s.save(force_full=True) is True
    assert getattr(s, "_m231c_pending_auth", None) is None
    assert s._m231c_l1_guard_ids == set(ids[10:])


def test_liver_cleanup_registers_removed_ids():
    from organs.body.PulseLiver import PulseLiver

    class _P:
        def remove(self, nid, purge_cold_index=False):
            return True

    class _K:
        def remove_node(self, nid, purge_cold_index=False):
            if nid == "node:fail":
                raise RuntimeError("boom")
            return True

    class _Snap:
        def __init__(self):
            self.got = []

        def note_l1_compacted(self, ids):
            self.got.extend(ids)

    pl = PulseLiver.__new__(PulseLiver)
    pl.node_pool = _P()
    pl._kal = _K()
    pl.snapshot = _Snap()
    pl._log = lambda *a, **k: None
    pl._m209_note_deleted = lambda nid: None
    _nodes = [_l1("node:a"), _l1("node:fail"), _l1("node:b")]
    n = pl._cleanup_source_l1(_nodes, "test", quiet=True, purge=True)
    assert n == 2
    assert sorted(pl.snapshot.got) == ["node:a", "node:b"]


def test_save_l1_empty_pool_writes_empty_snapshot(tmp_path):
    s, ids = _compact_setup(str(tmp_path), n=2, n_compact=2)
    s.node_pool = _Pool([])
    s.note_l1_compacted(ids)
    assert s.save_l1() is True
    _d = json.load(open(os.path.join(str(tmp_path), "l1.json"), encoding="utf-8"))
    assert _d.get("l1_count") == 0 and _d.get("nodes") == []


def test_save_l1_mixed_compacted_and_unaccounted_fails_closed(tmp_path):
    ids = [f"node:m{i}" for i in range(12)]
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    s.node_pool = _Pool([_l1(i) for i in ids[:10]])
    s.note_l1_compacted(ids[10:11])   # 1 条 compacted
    # ids[11] 无墓碑、无登记、无冷盘 → unaccounted
    assert s.save_l1() is False


def _trace_setup(tmp, tomb=None, cold_ids=None):
    ids = ["node:a", "node:b"]
    sp = os.path.join(tmp, "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(tmp, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    s.node_pool = _Pool([_l1("node:a")])
    if tomb:
        with open(os.path.join(tmp, "cold.tombstone.json"), "w", encoding="utf-8") as f:
            json.dump({i: {"ts": time.time(), "reason": "m198_purge"} for i in tomb}, f)
    if cold_ids:
        import pyarrow as pa
        import pyarrow.parquet as pq
        d = os.path.join(tmp, "cold"); os.makedirs(d, exist_ok=True)
        pq.write_table(pa.table({"node_id": list(cold_ids), "evol_level": ["L1"] * len(cold_ids)}),
                       os.path.join(d, "c.parquet"))
    return s


def test_save_l1_allows_traceable_cold_parquet_without_tombstone(tmp_path):
    s = _trace_setup(str(tmp_path), cold_ids=["node:b"])
    assert s.save_l1() is True
    assert any("[493.231C r4e-r3] L1守卫放行" in m for m in s.LOGS)


def test_save_l1_blocks_fully_evaporated(tmp_path):
    s = _trace_setup(str(tmp_path))
    assert s.save_l1() is False
    assert any("拒绝缩水" in m for m in s.LOGS)


def test_save_l1_startup_purge_plus_liver_compaction(tmp_path):
    ids = [f"node:x{i}" for i in range(12)]
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    s.node_pool = _Pool([])
    s.note_l1_compacted(ids[1:])
    with open(os.path.join(str(tmp_path), "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({ids[0]: {"ts": time.time(), "reason": "m198_purge"}}, f)
    assert s.save_l1() is True
    assert getattr(s, "_m231c_pending_auth", None) is None
    assert not any("拒绝缩水" in m for m in s.LOGS)


def test_save_main_allows_traceable(tmp_path):
    s = _trace_setup(str(tmp_path), tomb=["node:b"])
    s._last_saved_checksum = ""
    s._last_write_time = 0.0
    assert s.save(force_full=True) is True
    assert s._m231c_l1_guard_ids == {"node:a"}


def test_save_l1_mixed_traceable_and_unaccounted_fails_closed(tmp_path):
    ids = ["node:a", "node:b", "node:c"]
    sp = os.path.join(str(tmp_path), "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": [{"node_id": i} for i in ids]}, f)
    s = PulseSnapshot(os.path.join(str(tmp_path), "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = set(ids)
    s.node_pool = _Pool([_l1("node:a")])
    with open(os.path.join(str(tmp_path), "cold.tombstone.json"), "w", encoding="utf-8") as f:
        json.dump({"node:b": {"ts": time.time(), "reason": "m198_purge"}}, f)
    assert s.save_l1() is False
