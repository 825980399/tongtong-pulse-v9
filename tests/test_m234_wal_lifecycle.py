# -*- coding: utf-8 -*-
"""★493.234：m183 WAL 生命周期（检查点同清 + 墓碑防御 replay）。"""
import json
import os
import time

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot


def _snap(tmp):
    s = PulseSnapshot.__new__(PulseSnapshot)
    s.snapshot_path = os.path.join(tmp, "snap.json")
    s.l1_snapshot_path = os.path.join(tmp, "l1.json")
    s._m67_incremental_log_path = lambda: os.path.join(tmp, "snapshot_incremental.jsonl")
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    return s


def _wal_line(nid):
    n = PulseNode(value="v", keywords=["k"], evol_level="L1")
    n.node_id = nid
    return json.dumps({"op": "upsert", "ts": time.time(), "node_id": nid,
                       "node": n.to_dict()}, ensure_ascii=False, default=str)


def _write_wal(tmp, ids):
    p = os.path.join(tmp, "snapshot_incremental_m183.jsonl")
    with open(p, "w", encoding="utf-8") as f:
        for i in ids:
            f.write(_wal_line(i) + "\n")
    return p


def test_1_m183_clear_wal_archives_and_zeroes(tmp_path):
    s = _snap(str(tmp_path))
    _write_wal(str(tmp_path), ["node:a", "node:b"])
    s._m183_clear_wal()
    _p = os.path.join(str(tmp_path), "snapshot_incremental_m183.jsonl")
    assert not os.path.isfile(_p)
    assert any(f.startswith("snapshot_incremental_m183.jsonl.cleared.")
               for f in os.listdir(str(tmp_path)))
    assert s._m183_replay_wal([]) == 0


def test_2_full_checkpoint_clears_m183_wal(tmp_path):
    s = _snap(str(tmp_path))
    _write_wal(str(tmp_path), ["node:a"])
    s._full_save = lambda *a, **k: True
    s.save_parquet = lambda *a, **k: True
    s._m67_incremental_log_enabled = lambda: True
    s._m67_clear_incremental_log = lambda: None
    s._m425_last_json_write_sec = 0.0
    assert s._m67_full_checkpoint([], "cs", time.time()) is True
    assert not os.path.isfile(os.path.join(str(tmp_path), "snapshot_incremental_m183.jsonl"))


def _tomb(tmp, ids):
    p = os.path.join(tmp, "cold.tombstone.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({i: {"ts": time.time(), "reason": "m198_purge"} for i in ids}, f)


def test_3_replay_skips_tombstone_id(tmp_path):
    s = _snap(str(tmp_path))
    _write_wal(str(tmp_path), ["node:A"])
    _tomb(str(tmp_path), ["node:A"])
    nodes = []
    s._m183_replay_wal(nodes)
    assert [n.node_id for n in nodes] == []
    assert any("493.234B" in m for m in s.LOGS)


def test_4_replay_still_recovers_genuinely_new(tmp_path):
    s = _snap(str(tmp_path))
    _write_wal(str(tmp_path), ["node:B"])
    nodes = []
    s._m183_replay_wal(nodes)
    assert [n.node_id for n in nodes] == ["node:B"]


def test_5_replay_no_tombstone_file_fail_closed(tmp_path):
    s = _snap(str(tmp_path))
    _write_wal(str(tmp_path), ["node:C"])
    nodes = []
    s._m183_replay_wal(nodes)
    assert [n.node_id for n in nodes] == ["node:C"]
