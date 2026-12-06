# -*- coding: utf-8 -*-
"""★493.231C r3.3 I15：冷存赢家规则（主库 checksum 优先）+ S4 B。"""
import json
import os
import sys

import pyarrow as pa
import pyarrow.parquet as pq

from nucleus.mnemosyne.PulseNodePool import PulseNodePool

sys.path.insert(0, r"d:\xinrenlei\tongtong-pulse-v9\tools\ci")
import check_cold_index_relational as s4mod  # noqa: E402


def _pool():
    return PulseNodePool.__new__(PulseNodePool)


def _row(nid, ck, val, updated=1.0, ver=1):
    return {"node_id": nid, "checksum": ck, "value": val,
            "updated_at": updated, "version": ver, "evol_level": "L1"}


def test_1_prefers_main_checksum_over_order():
    p = _pool()
    rows = [(_row("n1", "old", "旧"), "z.parquet", 0, 0),
            (_row("n1", "new", "新"), "a.parquet", 0, 1)]
    sel, conf, st = p._cold_select_rows(rows, {"n1": "new"}, set())
    assert sel["n1"][0]["value"] == "新" and not conf


def test_2_reverse_order_still_main_checksum():
    p = _pool()
    rows = [(_row("n1", "new", "新"), "a.parquet", 0, 0),
            (_row("n1", "old", "旧"), "z.parquet", 0, 1)]
    sel, conf, _ = p._cold_select_rows(rows, {"n1": "new"}, set())
    assert sel["n1"][0]["checksum"] == "new"


def test_3_tombstone_never_selected():
    p = _pool()
    rows = [(_row("t1", "c", "v"), "a.parquet", 0, 0)]
    sel, conf, st = p._cold_select_rows(rows, {"t1": "c"}, {"t1"})
    assert sel == {} and st["duplicate_dropped"] == 0


def test_4_same_checksum_diff_value_conflict():
    p = _pool()
    rows = [(_row("n1", "c", "A"), "a.parquet", 0, 0),
            (_row("n1", "c", "B"), "b.parquet", 0, 1)]
    sel, conf, _st = p._cold_select_rows(rows, {"n1": "c"}, set())
    assert conf and conf[0]["type"] == "same_checksum_diff_value"


def test_5_cold_only_uses_latest_updated():
    p = _pool()
    rows = [(_row("c1", "x", "旧", updated=1.0), "a.parquet", 0, 0),
            (_row("c1", "y", "新", updated=9.0), "b.parquet", 0, 1)]
    sel, conf, st = p._cold_select_rows(rows, {}, set())
    assert sel["c1"][0]["value"] == "新" and st["cold_only"] == 1 and not conf


def test_6_deterministic_tie_and_idempotent():
    p = _pool()
    rows = [(_row("n1", "c", "v", updated=5.0, ver=2), "b.parquet", 0, 0),
            (_row("n1", "c", "v", updated=5.0, ver=2), "a.parquet", 0, 1)]
    a = p._cold_select_rows(rows, {"n1": "c"}, set())
    b = p._cold_select_rows(list(reversed(rows)), {"n1": "c"}, set())
    assert a[0]["n1"][1] == b[0]["n1"][1] == "a.parquet"


def test_7_s4_b_pass_and_fail(tmp_path):
    cold = tmp_path / "cold"
    cold.mkdir()
    ids = ["node:%d" % i for i in range(705)]
    pq.write_table(pa.table({"node_id": ids, "evol_level": ["L1"] * 705}),
                   str(cold / "part-0.parquet"))
    tomb = {i: {"ts": 1.0, "reason": "x"} for i in ids[:6]}
    (tmp_path / "cold.tombstone.json").write_text(json.dumps(tomb), encoding="utf-8")
    idx = {i: {"level": "L1"} for i in ids[6:]}
    (tmp_path / "cold.index.json").write_text(json.dumps(idx), encoding="utf-8")
    assert s4mod.main(["--cold-dir", str(cold)]) == 0
    idx2 = dict(idx)
    idx2["node:extra"] = {"level": "L1"}
    (tmp_path / "cold.index.json").write_text(json.dumps(idx2), encoding="utf-8")
    assert s4mod.main(["--cold-dir", str(cold)]) == 1


def test_8_s4_legacy_mode_ignores_tombstone(tmp_path):
    cold = tmp_path / "cold"
    cold.mkdir()
    ids = ["node:%d" % i for i in range(3)]
    pq.write_table(pa.table({"node_id": ids, "evol_level": ["L1"] * 3}),
                   str(cold / "part-0.parquet"))
    (tmp_path / "cold.tombstone.json").write_text(
        json.dumps({ids[0]: {"ts": 1.0, "reason": "x"}}), encoding="utf-8")
    (tmp_path / "cold.index.json").write_text(
        json.dumps({i: {"level": "L1"} for i in ids}), encoding="utf-8")
    assert s4mod.main(["--cold-dir", str(cold)]) == 1          # B：index 多 1
    assert s4mod.main(["--cold-dir", str(cold), "--legacy"]) == 0
