# -*- coding: utf-8 -*-
"""★493.231C：parquet 优先、L1 快照只补缺（幂等语义 + 装载顺序断言）。"""
import inspect
import json
import os
import tempfile

import nucleus.mnemosyne.PulseSnapshot as PSMOD
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

PSMOD._snapshot_path_whitelist_enabled = lambda: False

import main as main_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


class _Pool:
    def __init__(self, nodes):
        self.n = list(nodes)

    def get_all(self):
        return list(self.n)

    def get_all_including_evicted(self):
        return list(self.n)


def _l1(nid, value):
    n = PulseNode(value=value, keywords=["k"], evol_level="L1", space_path="/自我理解")
    n.node_id = nid
    return n


def test_parquet_value_wins_over_old_snapshot():
    p = PulseNodePool()
    p._cold_storage_enabled = False
    _clean = _l1("node:same", "干净正文")
    _old = _l1("node:same", "旧正文（由12条相关知识归纳）")
    _extra = _l1("node:extra", "快照独有正文")
    p.load_batch([_clean])
    p.load_batch([_old, _extra])   # 幂等：同 id 跳过，只补缺
    got = {n.node_id: n.value for n in p.sample_random(10)}
    assert got["node:same"] == "干净正文"
    assert got["node:extra"] == "快照独有正文"


def test_main_order_parquet_before_l1_snapshot():
    src = inspect.getsource(main_mod)
    _lazy = src.index("load_batch_lazy(restored_nodes)")
    _l1 = src.index("l1_nodes = self.snapshot.load_l1()")
    assert _l1 > _lazy, "L1 快照必须在 parquet 装载之后"
    assert "[493.231C] L1快照补缺=" in src


def test_has_node_does_not_activate():
    p = PulseNodePool()
    p._cold_storage_enabled = False
    n = _l1("node:hn", "正文")
    p.load_batch([n])
    _a0, _t0, _s0 = n.activation_count, n.last_activated, n.state
    _acc0 = dict(p._access_count)
    _tot0 = getattr(p, "_total_activated", 0)
    assert p.has_node("node:hn") is True
    assert (n.activation_count, n.last_activated, n.state) == (_a0, _t0, _s0)
    assert p._access_count == _acc0
    assert getattr(p, "_total_activated", 0) == _tot0
    assert p.has_node("node:nope") is False


def test_has_node_sees_cold_evicted_without_recall(monkeypatch):
    p = PulseNodePool()
    p._cold_storage_enabled = True
    p._cold_evicted.add("node:cold1")
    _warm0 = set(p._warm)
    monkeypatch.setattr(p, "_recall_cold_node",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得召回")))
    assert p.has_node("node:cold1", materializable_cold_ids={"node:cold1"}) is True
    assert set(p._warm) == _warm0


def test_main_loads_only_missing_l1():
    src = inspect.getsource(main_mod)
    assert "self.node_pool.has_node(_n231c.node_id," in src
    assert "_missing_l1" in src
    assert "self.node_pool.get(_n231c.node_id)" not in src
    assert "self.node_pool.load_batch(l1_nodes)" not in src


def test_has_node_cold_evicted_missing_index_is_false(monkeypatch):
    p = PulseNodePool()
    p._cold_storage_enabled = True
    p._cold_evicted.add("node:coldX")
    monkeypatch.setattr(p, "_recall_cold_node",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得召回")))
    assert p.has_node("node:coldX", materializable_cold_ids=set()) is False
    assert set(p._warm) == set()


def test_has_node_cold_evicted_indexed_is_true(monkeypatch):
    p = PulseNodePool()
    p._cold_storage_enabled = True
    p._cold_evicted.add("node:coldY")
    monkeypatch.setattr(p, "_recall_cold_node",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得召回")))
    assert p.has_node("node:coldY", materializable_cold_ids={"node:coldY"}) is True
    assert set(p._warm) == set()


def test_main_uses_materializable_cold_ids():
    src = inspect.getsource(main_mod)
    assert "_cold_ready = self.node_pool.materializable_cold_ids()" in src
    assert "materializable_cold_ids=_cold_ready" in src
    assert "_missing_l1" in src
    assert "self.node_pool.get(_n231c.node_id)" not in src
    assert "self.node_pool.load_batch(l1_nodes)" not in src


def test_save_l1_refuses_shrink():
    T = tempfile.mkdtemp(prefix="m231c3_")
    sp = os.path.join(T, "l1.json")
    s = PulseSnapshot(os.path.join(T, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    s._m231c_l1_guard_ids = {"node:a", "node:b", "node:c"}
    with open(sp, "w", encoding="utf-8") as f:
        f.write('{"nodes": []}')
    _before = open(sp, "rb").read()
    s.node_pool = _Pool([_l1("node:a", "A"), _l1("node:b", "B")])
    assert s.save_l1() is False
    assert open(sp, "rb").read() == _before
    assert any("拒绝缩水" in m for m in s.LOGS), s.LOGS


def test_save_locked_guard_before_parquet():
    s = PulseSnapshot.__new__(PulseSnapshot)
    s._m231c_l1_guard_ids = {"node:a", "node:b"}
    assert s._m231c_l1_shrink_missing({"node:a"}) == {"node:b"}
    src = inspect.getsource(PulseSnapshot._save_locked)
    assert src.index("_m231c_l1_guard()") < src.index("current_checksum =")


def _snap_with_l1(tmp, ids):
    sp = os.path.join(tmp, "l1.json")
    nodes = [{"node_id": i, "value": "v", "evol_level": "L1",
              "importance": "C", "version": 1} for i in ids]
    with open(sp, "w", encoding="utf-8") as f:
        json.dump({"nodes": nodes}, f)
    s = PulseSnapshot(os.path.join(tmp, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    return s, sp


def test_save_l1_fail_closed_when_guard_unavailable(tmp_path):
    s, sp = _snap_with_l1(str(tmp_path), ["node:a"])
    _before = open(sp, "rb").read()
    s._m231c_l1_guard_ids = None
    s.node_pool = _Pool([_l1("node:a", "A")])
    assert s.save_l1() is False
    assert open(sp, "rb").read() == _before
    assert any("守卫不可用" in m for m in s.LOGS), s.LOGS


def test_save_locked_fail_closed_when_guard_unavailable(tmp_path, monkeypatch):
    s, _sp = _snap_with_l1(str(tmp_path), ["node:a"])
    s._m231c_l1_guard_ids = None
    s.node_pool = _Pool([_l1("node:a", "A")])
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("不得进入写盘")
    monkeypatch.setattr(s, "_nodes_to_parquet_columns", _boom)
    assert s._save_locked() is False
    assert called["n"] == 0


def test_load_l1_guard_keeps_raw_ids_on_parse_failure(tmp_path, monkeypatch):
    s, sp = _snap_with_l1(str(tmp_path), ["node:a", "node:b", "node:c"])
    _orig = PulseNode.from_dict.__func__

    def _fd(cls, data):
        if str(data.get("node_id")) == "node:b":
            raise ValueError("坏节点")
        return _orig(cls, data)
    monkeypatch.setattr(PulseNode, "from_dict", classmethod(_fd))
    restored = s.load_l1()
    assert len(restored) == 2
    assert s._m231c_l1_guard_ids == {"node:a", "node:b", "node:c"}
    s.node_pool = _Pool(restored)
    assert s.save_l1() is False


def test_save_l1_refuses_empty_pool_when_guard_nonempty(tmp_path):
    s, sp = _snap_with_l1(str(tmp_path), ["node:a", "node:b"])
    _before = open(sp, "rb").read()
    s._m231c_l1_guard_ids = {"node:a", "node:b"}
    s.node_pool = _Pool([])
    assert s.save_l1() is False
    assert open(sp, "rb").read() == _before


def _raw_snap(tmp, text):
    sp = os.path.join(tmp, "l1.json")
    with open(sp, "w", encoding="utf-8") as f:
        f.write(text)
    s = PulseSnapshot(os.path.join(tmp, "snap.json"))
    s.l1_snapshot_path = sp
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    return s, sp


def test_load_l1_guard_unavailable_on_malformed_snapshot(tmp_path):
    s, sp = _raw_snap(str(tmp_path), '{"nodes": [THIS IS NOT JSON')
    _before = open(sp, "rb").read()
    assert s.load_l1() == []
    assert s._m231c_l1_guard_ids is None
    s.node_pool = _Pool([_l1("node:a", "A"), _l1("node:b", "B")])
    assert s.save_l1() is False
    assert open(sp, "rb").read() == _before


def test_load_l1_guard_unavailable_when_nodes_missing(tmp_path):
    s, sp = _raw_snap(str(tmp_path), '{"version": "v9.5"}')
    assert s.load_l1() == []
    assert s._m231c_l1_guard_ids is None
    s.node_pool = _Pool([_l1("node:a", "A")])
    assert s.save_l1() is False


def test_load_l1_guard_empty_on_valid_empty_snapshot(tmp_path):
    s, sp = _raw_snap(str(tmp_path), '{"nodes": []}')
    _before = open(sp, "rb").read()
    assert s.load_l1() == []
    assert s._m231c_l1_guard_ids == set()
    s.node_pool = _Pool([])
    assert s.save_l1() is True
    _d = json.load(open(sp, encoding="utf-8"))
    assert _d.get("l1_count") == 0 and _d.get("nodes") == []


def test_save_locked_fail_closed_after_malformed_load(tmp_path, monkeypatch):
    s, _sp = _raw_snap(str(tmp_path), '{"nodes": [BROKEN')
    s.load_l1()
    assert s._m231c_l1_guard_ids is None
    s.node_pool = _Pool([_l1("node:a", "A")])
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("不得写盘")
    monkeypatch.setattr(s, "_nodes_to_parquet_columns", _boom)
    assert s._save_locked() is False
    assert called["n"] == 0
