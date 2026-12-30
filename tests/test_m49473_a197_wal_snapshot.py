# -*- coding: utf-8 -*-
"""★493.473 A197 WP1–WP5 WAL 回放/JSON 回退/checksum 告警/JSON 备份/clear .1 测试（tmp_path）。"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


def _mk_snap(tmp_path):
    monkeypatch_keys = None
    s = PulseSnapshot(str(tmp_path / "bt_snap" / "snapshot.json"))
    s._use_parquet = False
    s._m183_wal_path = lambda: str(tmp_path / "wbucket" / "wal.jsonl")
    os.makedirs(os.path.dirname(s._m183_wal_path()), exist_ok=True)
    logs = []
    s._log = lambda lvl, msg: logs.append((lvl, str(msg)))
    return s, logs


def _node(value, nid=None):
    n = PulseNode(value=value, keywords=["k"], source_organ="test",
                  evol_level="L1")
    if nid:
        n.node_id = nid
    if not getattr(n, "checksum", ""):
        n.checksum = "c_" + value[:8]
    return n


def _wal_line(node, checksum=None, op="upsert"):
    d = node.to_dict()
    return json.dumps({
        "op": op, "ts": time.time(), "node_id": node.node_id,
        "checksum": checksum if checksum is not None else getattr(node, "checksum", ""),
        "node": d}, ensure_ascii=False)


def test_w1_rotated_replay_and_w2_override_and_w3_idempotent(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    s, logs = _mk_snap(tmp_path)
    a = _node("snapshotA", "idA")
    b = _node("rotatedB", "idB")
    wal = s._m183_wal_path()
    with open(wal + ".1", "w", encoding="utf-8") as f:
        f.write(_wal_line(b) + "\n")
    nodes = [a]
    n = s._m183_replay_wal(nodes)
    assert n == 1 and len(nodes) == 2
    assert {x.node_id for x in nodes} == {"idA", "idB"}
    assert not os.path.exists(wal + ".1")
    assert list(os.path.dirname(wal) and tmp_path.joinpath("wbucket").glob("wal.jsonl.1.replayed.*"))

    # W2：.1 与主 WAL 同 id 不同 checksum → 主 WAL 胜
    s2, _ = _mk_snap(tmp_path / "w2")
    x = _node("v1", "idX")
    x.checksum = "cs1"
    d2 = x.to_dict()
    d2["value"] = "v2-main"
    d2["checksum"] = "cs2"
    with open(s2._m183_wal_path() + ".1", "w", encoding="utf-8") as f:
        f.write(json.dumps({"op": "upsert", "ts": 1, "node_id": "idX",
                            "checksum": "cs1", "node": x.to_dict()},
                           ensure_ascii=False) + "\n")
    with open(s2._m183_wal_path(), "w", encoding="utf-8") as f:
        f.write(json.dumps({"op": "upsert", "ts": 2, "node_id": "idX",
                            "checksum": "cs2", "node": d2},
                           ensure_ascii=False) + "\n")
    nodes2 = []
    s2._m183_replay_wal(nodes2)
    assert len(nodes2) == 1
    assert nodes2[0].node_id == "idX"
    assert nodes2[0].value == "v2-main" and nodes2[0].checksum == "cs2"

    # W3：同 WAL 连续回放两次幂等（rename 失败场景保留 WAL，再回放）
    s3, _ = _mk_snap(tmp_path / "w3")
    y = _node("idemY", "idY")
    with open(s3._m183_wal_path(), "w", encoding="utf-8") as f:
        f.write(_wal_line(y) + "\n")
    real_rename = os.rename
    def _no_rename(a_, b_):
        if ".replayed" in str(b_):
            raise OSError("simulated rename fail")
        return real_rename(a_, b_)
    monkeypatch.setattr(os, "rename", _no_rename)
    nodes3 = []
    assert s3._m183_replay_wal(nodes3) == 1
    assert s3._m183_replay_wal(nodes3) == 0
    assert len(nodes3) == 1 and nodes3[0].node_id == "idY"
    assert os.path.exists(s3._m183_wal_path())  # rename 失败保留原文件
    monkeypatch.setattr(os, "rename", real_rename)
    s3._m183_replay_wal(nodes3)
    assert not os.path.exists(s3._m183_wal_path())


def test_w4_bad_line_skipped_with_warning(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    s, logs = _mk_snap(tmp_path)
    g = _node("goodNode", "idG")
    with open(s._m183_wal_path(), "w", encoding="utf-8") as f:
        f.write("{bad json line\n")
        f.write(_wal_line(g) + "\n")
    nodes = []
    n = s._m183_replay_wal(nodes)
    assert n == 1 and len(nodes) == 1 and nodes[0].node_id == "idG"
    assert any("坏行" in m for _, m in logs)


def test_w7_rename_exception_keeps_original_then_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    s, logs = _mk_snap(tmp_path)
    z = _node("renameZ", "idZ")
    with open(s._m183_wal_path(), "w", encoding="utf-8") as f:
        f.write(_wal_line(z) + "\n")
    real_rename = os.rename
    fail = {"on": True}
    def _rk(a_, b_):
        if fail["on"] and ".replayed" in str(b_):
            raise OSError("rename boom")
        return real_rename(a_, b_)
    monkeypatch.setattr(os, "rename", _rk)
    nodes = []
    assert s._m183_replay_wal(nodes) == 1
    assert os.path.exists(s._m183_wal_path())
    assert any("归档失败" in m for _, m in logs)
    fail["on"] = False
    s._m183_replay_wal(nodes)
    assert len(nodes) == 1 and not os.path.exists(s._m183_wal_path())


def test_w9_concurrent_append_and_replay_no_partial(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    s, logs = _mk_snap(tmp_path)
    # 直接并发向 WAL 追加合法行 + 回放；不应崩溃/半行
    def _append_many(start):
        from nucleus.data.atomic_io import lock_for as _lf
        for i in range(10):
            nd = _node(f"c{start}_{i}", f"id{start}_{i}")
            with _lf(s._m183_wal_path()):
                with open(s._m183_wal_path(), "a", encoding="utf-8") as f:
                    f.write(_wal_line(nd) + "\n")
                    f.flush()
    t1 = threading.Thread(target=_append_many, args=(1,))
    t2 = threading.Thread(target=_append_many, args=(2,))
    nodes = []
    t1.start(); t2.start()
    s._m183_replay_wal(nodes)
    t1.join(); t2.join()
    s._m183_replay_wal(nodes)
    # 所有完整 JSON 行均可被解析（无半行崩溃）
    for nd in nodes:
        assert isinstance(nd, PulseNode)


def test_w6_json_fallback_replays_wal(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    monkeypatch.setattr(config, "ENABLE_SNAPSHOT_PATH_WHITELIST", False)
    s, logs = _mk_snap(tmp_path)
    snap_node = _node("jsonSnap", "idS")
    wal_node = _node("walOnly", "idW")
    os.makedirs(os.path.dirname(s.snapshot_path), exist_ok=True)
    with open(s.snapshot_path, "w", encoding="utf-8") as f:
        json.dump({"version": "v9.5", "nodes": [snap_node.to_dict()],
                   "node_list_checksum": "", "total_nodes_all": 1}, f, ensure_ascii=False)
    with open(s._m183_wal_path(), "w", encoding="utf-8") as f:
        f.write(_wal_line(wal_node) + "\n")
    monkeypatch.setattr(config, "ENABLE_M67_INCREMENTAL_LOG", False, raising=False)
    nodes = s._load_internal(full_load=True)
    assert {x.node_id for x in nodes} == {"idS", "idW"}
    # 开关关：旧行为不调用 WAL 回放（WAL 保留）
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", False)
    s2, _ = _mk_snap(tmp_path / "off")
    os.makedirs(os.path.dirname(s2.snapshot_path), exist_ok=True)
    with open(s2.snapshot_path, "w", encoding="utf-8") as f:
        json.dump({"version": "v9.5", "nodes": [snap_node.to_dict()],
                   "node_list_checksum": "", "total_nodes_all": 1}, f, ensure_ascii=False)
    with open(s2._m183_wal_path(), "w", encoding="utf-8") as f:
        f.write(_wal_line(wal_node) + "\n")
    nodes_off = s2._load_internal(full_load=True)
    assert {x.node_id for x in nodes_off} == {"idS"}
    assert os.path.exists(s2._m183_wal_path())


def test_w5_w10_mismatch_warning_corrupt_copy_and_backup_recovery(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SNAPSHOT_SAVE_JSON_BACKUP", True)
    monkeypatch.setattr(config, "M49468_JSON_BACKUP_MAX_MB", 64)
    s, logs = _mk_snap(tmp_path)
    good_b = _node("backupNode", "idBk")
    # 写备份（含 nodes）
    ok = s._m49473_save_json_backup(
        {"version": "v9.5", "nodes": [good_b.to_dict()],
         "node_list_checksum": "BK", "extra_state": {"x": 1}}, [good_b])
    assert ok is True
    bp = s._m49473_json_backup_path()
    assert os.path.isfile(bp)
    # 主快照文件存在（供损坏副本复制）
    os.makedirs(os.path.dirname(s.snapshot_path), exist_ok=True)
    with open(s.snapshot_path, "w", encoding="utf-8") as f:
        f.write('{"broken snapshot": 1}')
    cur = [_node("corruptMain", "idM")]
    data = {"node_list_checksum": "EXPECT_DIFF", "node_count_at_save": 1}
    ok2 = s._verify_integrity(data, cur)
    assert ok2 is True
    assert len(cur) == 1 and cur[0].node_id == "idBk"
    assert any("校验和不匹配" in m for _, m in logs)
    assert any("JSON 备份恢复" in m for _, m in logs)
    assert list(tmp_path.joinpath("bt_snap").glob("snapshot.json.corrupt.*"))
    # W10 无备份可用：删备份后再触发 mismatch
    os.remove(bp)
    logs.clear()
    cur2 = [_node("corruptMain2", "idM2")]
    s._verify_integrity(data, cur2)
    assert any("无备份可用" in m for _, m in logs)
    # 开关关旧行为：不归档损坏副本/不恢复（无 corrupt 新文件）
    monkeypatch.setattr(config, "SNAPSHOT_SAVE_JSON_BACKUP", False)
    before = len(list(tmp_path.joinpath("bt_snap").glob("snapshot.json.corrupt.*")))
    s._verify_integrity(data, cur2)
    after = len(list(tmp_path.joinpath("bt_snap").glob("snapshot.json.corrupt.*")))
    assert after == before


def test_w10_json_backup_single_retention_cap_atomic_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "M49468_JSON_BACKUP_MAX_MB", 64)
    s, logs = _mk_snap(tmp_path)
    sd = os.path.dirname(s.snapshot_path)
    os.makedirs(sd, exist_ok=True)
    # 旧历史文件不在清理范围
    other1 = os.path.join(sd, "snapshot_old.json")
    other2 = os.path.join(sd, "snap.bak_m231_20261201")
    open(other1, "w").write("old")
    open(other2, "w").write("old2")
    for i in range(3):
        nd = _node(f"ret{i}", f"idR{i}")
        assert s._m49473_save_json_backup(
            {"version": "v9.5", "nodes": [nd.to_dict()]}, [nd]) is True
    baks = [x for x in os.listdir(sd) if x.endswith("m49473_json_bak")]
    assert len(baks) == 1
    assert os.path.isfile(other1) and os.path.isfile(other2)
    # 超 64MB（用极小上限模拟）跳过+WARNING、无半文件、旧备份不坏
    old_bak = open(s._m49473_json_backup_path(), "rb").read()
    assert json.loads(old_bak.decode("utf-8"))["nodes"][0]["node_id"] == "idR2"
    monkeypatch.setattr(config, "M49468_JSON_BACKUP_MAX_MB", 0.000001)
    logs.clear()
    big = _node("x" * 2000, "idBig")
    assert s._m49473_save_json_backup({"version": "v9.5", "nodes": [big.to_dict()]}, [big]) is False
    assert any("超上限" in m for _, m in logs)
    assert open(s._m49473_json_backup_path(), "rb").read() == old_bak
    assert not list(sd and tmp_path.joinpath("bt_snap").glob("*.tmp*"))
    # ★493.473补正 P1-1：大快照流式上限——不得先对全量节点调用 to_dict/构造大 JSON
    monkeypatch.setattr(config, "M49468_JSON_BACKUP_MAX_MB", 0.001)
    called = {"n": 0}

    class _CountingNode:
        def __init__(self, idx):
            self.idx = idx

        def to_dict(self):
            called["n"] += 1
            return {"node_id": f"bulk{self.idx}", "value": "y" * 200}

    many = [_CountingNode(i) for i in range(50)]
    logs.clear()
    assert s._m49473_save_json_backup({"version": "v9.5"}, many) is False
    assert called["n"] < len(many), f"超限路径不应全量 to_dict: {called['n']}"
    assert any("超上限" in m for _, m in logs)
    assert open(s._m49473_json_backup_path(), "rb").read() == old_bak
    assert not list(sd and tmp_path.joinpath("bt_snap").glob("*.tmp*"))
    # 原子替换异常旧备份不坏 / 无半文件 / 临时文件清理
    monkeypatch.setattr(config, "M49468_JSON_BACKUP_MAX_MB", 64)
    monkeypatch.setattr(s, "_m49473_replace_backup",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    nd2 = _node("atomicfail", "idAF")
    assert s._m49473_save_json_backup({"version": "v9.5", "nodes": [nd2.to_dict()]}, [nd2]) is False
    assert open(s._m49473_json_backup_path(), "rb").read() == old_bak
    assert not list(sd and tmp_path.joinpath("bt_snap").glob("*.tmp*"))


def test_w8_clear_wal_archives_main_and_dot1_and_rotation_archives_old_dot1(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    s, logs = _mk_snap(tmp_path)
    wal = s._m183_wal_path()
    with open(wal, "w", encoding="utf-8") as f:
        f.write("{}\n")
    with open(wal + ".1", "w", encoding="utf-8") as f:
        f.write("{}\n")
    s._m183_clear_wal()
    assert not os.path.exists(wal)
    assert not os.path.exists(wal + ".1")
    d = os.path.dirname(wal)
    assert any(x.startswith("wal.jsonl.cleared.") for x in os.listdir(d))
    assert any(x.startswith("wal.jsonl.1.cleared.") for x in os.listdir(d))
    # 归档失败保留原文件 + WARNING
    with open(wal, "w", encoding="utf-8") as f:
        f.write("{}\n")
    real_rename = os.rename
    monkeypatch.setattr(os, "rename",
                        lambda a_, b_: (_ for _ in ()).throw(OSError("clear rename fail")))
    logs.clear()
    s._m183_clear_wal()
    assert os.path.exists(wal)
    assert any("归档失败" in m for _, m in logs)
    monkeypatch.setattr(os, "rename", real_rename)
    # 开关关：旧行为（主归档、.1 不消费）
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", False)
    s2, _ = _mk_snap(tmp_path / "offclear")
    w2 = s2._m183_wal_path()
    open(w2, "w").write("{}\n")
    open(w2 + ".1", "w").write("{}\n")
    s2._m183_clear_wal()
    assert not os.path.exists(w2)
    assert os.path.exists(w2 + ".1")


def test_w8_rotation_archives_old_dot1_instead_of_remove(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_WAL_REPLAY_ROTATED", True)
    s, logs = _mk_snap(tmp_path)
    wal = s._m183_wal_path()
    with open(wal, "w", encoding="utf-8") as f:
        f.write("{}\n{}\n")
    with open(wal + ".1", "w", encoding="utf-8") as f:
        f.write('{"old": 1}\n')
    s.INCREMENTAL_WAL_MAX_LINES = 1
    nd = _node("rotNew", "idRot")
    s._get_changed_nodes = lambda saved: ([nd], {nd.node_id: getattr(nd, "checksum", "")})
    s._m183_append_wal([nd])
    d = os.path.dirname(wal)
    names = os.listdir(d)
    assert any(".1.archived." in n for n in names), names
    assert os.path.exists(wal + ".1")
    assert os.path.exists(wal)
