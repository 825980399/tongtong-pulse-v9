# -*- coding: utf-8 -*-
"""★493.222：retired_* 下线（权重/provider/查询/融合/脚本 dry-run）。"""
import json
import os
import sys

import pyarrow as pa
import pyarrow.parquet as pq

import nucleus.semantic.VectorStore as vs_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from nucleus.semantic.VectorStore import QUALITY_FLAG_WEIGHTS, VectorStore, _quality_weight
from organs.body.PulseLiver import PulseLiver

sys.path.insert(0, r"d:\xinrenlei\tongtong-pulse-v9\tools")


def test_1_provider_retired_zero_weight():
    st = VectorStore.__new__(VectorStore)
    st.set_quality_flag_provider(lambda nid: "retired_alias")
    assert _quality_weight(st._quality_flag_provider("node:x")) == 0.0


def test_2_weights_table_has_retired():
    assert QUALITY_FLAG_WEIGHTS["retired_alias"] == 0.0
    assert QUALITY_FLAG_WEIGHTS["retired_short"] == 0.0


def test_3_pool_query_excludes_retired():
    p = PulseNodePool()
    p._cold_storage_enabled = False
    _clean = PulseNode(value="正常知识", keywords=["k"], evol_level="L1", source_organ="t222")
    _ret = PulseNode(value="已下线噪音", keywords=["k"], evol_level="L1", source_organ="t222")
    _ret.quality_flag = "retired_alias"
    p.load_batch([_clean, _ret])
    got = {n.node_id for n in p.sample_random(10)}
    assert _clean.node_id in got
    assert _ret.node_id not in got


def test_4_fuse_skips_retired():
    pl = PulseLiver.__new__(PulseLiver)
    a = PulseNode(value="a", keywords=["k"], evol_level="L2")
    b = PulseNode(value="b", keywords=["k"], evol_level="L2")
    b.quality_flag = "retired_short"
    out = pl._m222_drop_retired([a, b])
    assert [n.node_id for n in out] == [a.node_id]


def test_5_apply_dry_run_no_write(tmp_path, monkeypatch, capsys):
    import m222_downline_apply as mod
    kdir = tmp_path / "knowledge"
    (kdir / "parquet" / "evol_level=L1").mkdir(parents=True)
    t = pa.table({"node_id": ["node:x"], "quality_flag": ["placeholder_alias"],
                  "value": ["v"]})
    f = kdir / "parquet" / "evol_level=L1" / "part-0.parquet"
    pq.write_table(t, str(f))
    src = tmp_path / "src.json"
    src.write_text(json.dumps({"total": 1, "items": [
        {"node_id": "node:x", "quality_flag": "placeholder_alias"}]}), encoding="utf-8")
    monkeypatch.setattr(mod, "K", str(kdir))
    monkeypatch.setattr(mod, "SRC", str(src))
    monkeypatch.setattr(mod, "AUDIT", str(tmp_path / "audit.json"))
    monkeypatch.setattr(vs_mod, "get_vector_store",
                        lambda: (_ for _ in ()).throw(RuntimeError("skip")))
    before = f.read_bytes()
    assert mod.main([]) == 0
    assert f.read_bytes() == before
    out = capsys.readouterr().out
    assert "名单=1" in out and "parquet 行=1" in out
