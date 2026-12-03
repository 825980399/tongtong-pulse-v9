# -*- coding: utf-8 -*-
"""★493.212：压缩源 L1 全量穿死（ephemeral 也 purge）+ 对账脚本。"""
import json
import os
import sys
import types

import pyarrow as pa
import pyarrow.parquet as pq

from organs.body.PulseLiver import PulseLiver

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
sys.path.insert(0, os.path.join(ROOT, "tools", "xingrui"))


class _KAL:
    def __init__(self):
        self.calls = []

    def remove_node(self, nid, **kw):
        self.calls.append((nid, kw))
        return True


def test_1_cleanup_purge_true():
    pl = PulseLiver.__new__(PulseLiver)
    pl._kal = _KAL()
    pl.node_pool = types.SimpleNamespace(remove=lambda *a, **k: True)
    pl._log = lambda *a, **k: None
    pl._m209_note_deleted = lambda nid: None
    n = types.SimpleNamespace(node_id="node:x")
    assert pl._cleanup_source_l1([n], tag="test", purge=True) == 1
    assert pl._kal.calls[0][1].get("purge_cold_index") is True


def test_2_call_sites_are_purge_true():
    src = open(os.path.join(ROOT, "organs", "body", "PulseLiver.py"), encoding="utf-8").read()
    assert '_cleanup_source_l1(nodes, tag="批量编码", purge=True)' in src
    assert '_cleanup_source_l1(nodes, tag="新建L2", purge=True)' in src
    assert "purge=not getattr(l2_node" not in src


def _mk_root(tmp_path, hot_ids, cold_ids, tomb_ids, idx_ids):
    kdir = tmp_path / "data" / "knowledge"
    (kdir / "parquet" / "evol_level=L1").mkdir(parents=True)
    (kdir / "cold").mkdir(parents=True)
    pq.write_table(pa.table({"node_id": list(hot_ids)}),
                   str(kdir / "parquet" / "evol_level=L1" / "part-0.parquet"))
    pq.write_table(pa.table({"node_id": list(cold_ids), "value": ["v"] * len(cold_ids),
                             "space_path": ["/p"] * len(cold_ids)}),
                   str(kdir / "cold" / "part-0.parquet"))
    (kdir / "cold.index.json").write_text(json.dumps({i: {} for i in idx_ids}), encoding="utf-8")
    (kdir / "cold.tombstone.json").write_text(json.dumps({i: {} for i in tomb_ids}),
                                              encoding="utf-8")
    return kdir


def test_3_default_index_judge_and_empty_index(tmp_path):
    import cold_compact_212 as cc
    kdir = _mk_root(tmp_path, ["a"], ["a", "b", "tomb", "c1", "c2"], ["tomb"], ["a", "b"])
    assert cc.main(["--root", str(tmp_path)]) == 0
    assert pq.read_table(str(kdir / "cold" / "part-0.parquet")).num_rows == 5

    empty = tmp_path / "empty"
    (empty / "data" / "knowledge" / "cold").mkdir(parents=True)
    assert cc.main(["--root", str(empty)]) == 2


def test_4_apply_keeps_index_minus_tombstone(tmp_path):
    import cold_compact_212 as cc
    kdir = _mk_root(tmp_path, ["a"], ["a", "b", "tomb", "c1", "c2"], ["tomb"], ["a", "b"])
    _idx_before = (kdir / "cold.index.json").read_text(encoding="utf-8")
    assert cc.main(["--root", str(tmp_path), "--apply"]) == 0
    files = [f for f in os.listdir(str(kdir / "cold")) if f.endswith(".parquet")]
    assert files == ["part-0.parquet"]
    t = pq.read_table(str(kdir / "cold" / "part-0.parquet"))
    assert sorted(t.column("node_id").to_pylist()) == ["a", "b"]
    assert any(d.startswith("_backup_") for d in os.listdir(str(kdir / "cold_backup")))
    assert (kdir / "cold.index.json").read_text(encoding="utf-8") == _idx_before
    assert (kdir / "cold.tombstone.json").exists()


def test_5_hot_judge_is_diagnostic_only(tmp_path):
    import cold_compact_212 as cc
    kdir = _mk_root(tmp_path, ["a"], ["a", "b", "tomb", "c1", "c2"], ["tomb"], ["a", "b"])
    assert cc.main(["--root", str(tmp_path), "--hot-judge"]) == 0
    assert pq.read_table(str(kdir / "cold" / "part-0.parquet")).num_rows == 5
    assert cc.main(["--root", str(tmp_path), "--hot-judge", "--apply"]) == 2
