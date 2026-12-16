# -*- coding: utf-8 -*-
import os, time
import pytest
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot
from nucleus.organ_identity import resolve_organ_key
from organs.body.PulseBloodVessel import PulseBloodVessel


def _node(i, lv):
    n = PulseNode.from_dict({
        "node_id": f"node_493367_{i}_{lv}", "value": f"真实测试节点内容_{i}_{lv}",
        "keywords": [f"kw_{i}_{lv}"], "evol_level": lv, "importance": "C",
        "abstraction": 0.3, "created_at": 1000.0 + i, "last_activated": 900.0 + i,
        "activation_count": 1, "space_path": "/测试/493367", "state": "active",
        "source_organ": "test", "trigger_reason": "493367", "checksum": f"cs_{i}_{lv}",
        "ephemeral": False, "version": 1})
    return n


def _pool(nodes):
    p = PulseNodePool(max_hot=100000, max_warm=100000)
    for n in nodes:
        p.add(n)
    return p


def _mtime(d):
    if not os.path.isdir(d):
        return 0
    ms = []
    for r, _, fs in os.walk(d):
        for f in fs:
            ms.append(os.path.getmtime(os.path.join(r, f)))
    return max(ms) if ms else 0


def test_a136_partition_isolation_degrade_and_recover(tmp_path):
    l1 = [_node(i, "L1") for i in range(5)]
    l23 = [_node(i, "L2") for i in range(100)] + [_node(200, "L3")]
    snap = PulseSnapshot(snapshot_path=str(tmp_path / "snap.json"))
    snap.parquet_dir = str(tmp_path / "parquet")
    snap.l1_snapshot_path = str(tmp_path / "l1_snapshot.json")
    snap._use_parquet = True
    snap.INCREMENTAL_MIN_INTERVAL = 0
    snap.node_pool = _pool(l1 + l23)
    logs = []
    snap._log = lambda level, msg, *a, **k: logs.append(str(msg))
    assert snap.save(force_full=True) is True
    l1_dir = os.path.join(snap.parquet_dir, "evol_level=L1")
    l23_dirs = [os.path.join(snap.parquet_dir, d) for d in os.listdir(snap.parquet_dir) if "L1" not in d.upper()]
    l1_mt1 = _mtime(l1_dir); l23_mt1 = _mtime(snap.parquet_dir)
    time.sleep(0.05)
    # 模拟 5 个 L1 从内存池消失（基线仍有 5 个）
    snap.node_pool = _pool(l23)
    assert snap.save(force_full=True) is True
    assert getattr(snap, "_m231c_l1_guard_blocked", None)
    assert any("已降级：L1 分区跳过" in x for x in logs)
    assert any("L1 分区跳过" in x for x in logs)
    assert _mtime(l1_dir) == l1_mt1
    assert _mtime(snap.parquet_dir) > l23_mt1
    # 恢复 5 个 L1 → 恢复守卫并写 L1
    time.sleep(0.05)
    snap.node_pool = _pool(l1 + l23)
    assert snap.save(force_full=True) is True
    assert getattr(snap, "_m231c_l1_guard_blocked", None) is None
    assert any("L1守卫恢复" in x for x in logs)
    assert _mtime(l1_dir) > l1_mt1


def test_a136_normal_save_no_degrade(tmp_path):
    l1 = [_node(i, "L1") for i in range(2)]
    l23 = [_node(8, "L2")]
    snap = PulseSnapshot(snapshot_path=str(tmp_path / "snap.json"))
    snap.parquet_dir = str(tmp_path / "parquet")
    snap.l1_snapshot_path = str(tmp_path / "l1_snapshot.json")
    snap._use_parquet = True; snap.INCREMENTAL_MIN_INTERVAL = 0
    snap.node_pool = _pool(l1 + l23)
    logs = []
    snap._log = lambda level, msg, *a, **k: logs.append(str(msg))
    assert snap.save(force_full=True) is True
    assert getattr(snap, "_m231c_l1_guard_blocked", None) is None
    assert not any("已降级：L1 分区跳过" in x for x in logs)


def test_a48_framework_silence_exempt():
    v = PulseBloodVessel()
    assert resolve_organ_key("框架") in v._exempt_organs
