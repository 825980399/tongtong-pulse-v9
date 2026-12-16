# -*- coding: utf-8 -*-
import inspect, json, os, threading, time
import pytest
import nucleus.mnemosyne.PulseSnapshot as psmod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


def _node(i, lv="L1"):
    return PulseNode.from_dict({
        "node_id": f"node_493368_{i}_{lv}", "value": f"真实节点内容_{i}_{lv}",
        "keywords": [f"kw368_{i}"], "evol_level": lv, "importance": "C",
        "abstraction": 0.3, "created_at": 1000.0+i, "last_activated": 900.0+i,
        "activation_count": 1, "space_path": "/测试/493368", "state": "active",
        "source_organ": "test", "trigger_reason": "493368", "checksum": f"cs368_{i}",
        "ephemeral": False, "version": 1})


def _pool(nodes, tmp_path):
    p = PulseNodePool(max_hot=100000, max_warm=100000)
    p._cold_dir = str(tmp_path / "cold")
    for n in nodes:
        p.add(n)
    return p


def _snap(tmp_path, nodes):
    s = PulseSnapshot(snapshot_path=str(tmp_path / "snap.json"))
    s.parquet_dir = str(tmp_path / "parquet")
    s.l1_snapshot_path = str(tmp_path / "l1_snapshot.json")
    s._use_parquet = True; s.INCREMENTAL_MIN_INTERVAL = 0
    s.node_pool = _pool(nodes, tmp_path)
    s._log = lambda level, msg, *a, **k: logs.append(str(msg))
    return s

logs = []


def test_r1_r2_r3_and_manifest(tmp_path):
    global logs
    logs = []
    nodes = [_node(i) for i in range(3)]
    s = _snap(tmp_path, nodes)
    tomb_id = nodes[0].node_id
    s.node_pool._m208_add_tombstone(tomb_id, reason="m198_purge")  # 内存墓碑未落盘
    assert s.save(force_full=True) is True
    assert s._m231c_l1_guard_ids == {nodes[1].node_id, nodes[2].node_id}
    man = json.loads((tmp_path / "snapshot_manifest.json").read_text(encoding="utf-8"))
    assert man["l1_state"] == "ok" and man["consecutive_degraded"] == 0
    # save_l1 同样剔除墓碑
    assert s.save_l1() is True
    assert s._m231c_l1_guard_ids == {nodes[1].node_id, nodes[2].node_id}
    # R2 classify 内存墓碑 force 落盘
    s2 = _snap(tmp_path / "c2", nodes)
    s2._m231c_compacted_ids = {}
    s2.node_pool._m208_add_tombstone(nodes[2].node_id, reason="m198_purge")
    prom, comp, trace, unacc = s2._m231c_classify_missing({nodes[2].node_id})
    assert nodes[2].node_id in trace and not unacc
    disk_t = os.path.join(str(tmp_path / "c2"), "cold.tombstone.json")
    assert os.path.isfile(disk_t) and nodes[2].node_id in json.load(open(disk_t, encoding="utf-8"))
    # R2 复现 12:11：基线3 池2 缺1在内存墓碑 → save 放行 traceable=1 不出拒绝缩水
    logs = []
    s3 = _snap(tmp_path / "c3", nodes)
    assert s3.save(force_full=True) is True
    s3.node_pool = _pool(nodes[1:], tmp_path / "c3")
    s3.node_pool._cold_dir = str(tmp_path / "c3" / "cold")
    # 重新挂同一墓碑所在目录
    s3.node_pool._m208_add_tombstone(tomb_id, reason="m198_purge")
    assert s3.save(force_full=True) is True
    assert any("traceable=1" in x for x in logs)
    assert not any("拒绝缩水" in x for x in logs)


def test_r3_ttl_and_same_source(tmp_path):
    assert inspect.signature(PulseSnapshot.note_l1_compacted).parameters["ttl_sec"].default == psmod._M231C_COMPACTED_TTL_SEC == 21600.0
    s = _snap(tmp_path / "ttl", [_node(0)])
    s._m231c_compacted_ids = {}
    s.note_l1_compacted(["nid_x"])
    s._m231c_compacted_ids["nid_x"] = time.time() - 1000.0
    assert "nid_x" in s._m231c_classify_missing({"nid_x"})[1]
    s._m231c_compacted_ids["nid_x"] = time.time() - 30000.0
    assert "nid_x" in s._m231c_classify_missing({"nid_x"})[3]


def test_r1b_no_tombstone_baseline_all(tmp_path):
    nodes = [_node(i) for i in range(3)]
    s = _snap(tmp_path, nodes)
    assert s.save(force_full=True) is True
    assert s._m231c_l1_guard_ids == {n.node_id for n in nodes}


def test_infofield_adaptive_pool_ready():
    from nucleus.field.InfoField import InfoField
    o = InfoField()
    try:
        assert o._task_pool_ready is True and o._adaptive_task_pool is not None
        box = {}
        ev = threading.Event()
        def fn():
            box["ident"] = threading.get_ident(); box["name"] = threading.current_thread().name; ev.set()
        assert o.submit_adaptive_task(fn, task_name="test368") is True
        assert ev.wait(5) and box["ident"] != threading.get_ident() and "AdaptiveTask" in box["name"]
        o._load_level = "critical"; o._adjust_adaptive_pool()
        assert o._adaptive_task_pool is None and o._task_pool_ready is False
        o._load_level = "light"; o._adjust_adaptive_pool()
        assert o._adaptive_task_pool is not None and o._task_pool_ready is True
    finally:
        o.shutdown()


def test_m368_manifest_stale_guard_and_recover(tmp_path):
    global logs; logs = []
    l1 = [_node(i) for i in range(5)]
    l23 = [_node(i, "L2") for i in range(100)] + [_node(9, "L3")]
    s = _snap(tmp_path, l1 + l23)
    assert s.save(force_full=True) is True
    man_p = tmp_path / "snapshot_manifest.json"
    assert json.loads(man_p.read_text(encoding="utf-8"))["l1_state"] == "ok"
    inc_before = os.path.isfile(s._m67_incremental_log_path())
    s.node_pool = _pool(l23, tmp_path)
    s.node_pool._cold_dir = str(tmp_path / "cold")
    assert s.save(force_full=True) is True
    man = json.loads(man_p.read_text(encoding="utf-8"))
    assert man["l1_state"] == "stale_guard" and man["l1_missing"] >= 1 and man["consecutive_degraded"] >= 1
    if inc_before:
        assert os.path.isfile(s._m67_incremental_log_path())
    s.node_pool = _pool(l1 + l23, tmp_path)
    s.node_pool._cold_dir = str(tmp_path / "cold")
    assert s.save(force_full=True) is True
    assert json.loads(man_p.read_text(encoding="utf-8"))["l1_state"] == "ok"
