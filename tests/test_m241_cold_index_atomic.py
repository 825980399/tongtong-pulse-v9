# -*- coding: utf-8 -*-
"""★493.241：冷索引原子写 / 路径归一 / D-222-1 / D-229-1 轻采样。"""
import json
import os
import subprocess
import sys
import threading

import pyarrow as pa
import pyarrow.parquet as pq

from nucleus.mnemosyne.PulseNodePool import PulseNodePool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _write_main(tmp_path):
    d = tmp_path / "parquet" / "evol_level=L1"
    d.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist([
        {"node_id": "node:other", "value": "x", "checksum": "ckother",
         "importance": "C", "version": 1, "updated_at": 1.0}]), d / "part.parquet")


def _write_cold(tmp_path):
    d = tmp_path / "cold"
    d.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist([
        {"node_id": "node:c0", "value": "v0", "checksum": "ck0",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0},
        {"node_id": "node:c1", "value": "v1", "checksum": "ck1",
         "evol_level": "L1", "importance": "C", "version": 1, "updated_at": 1.0},
    ]), d / "p0.parquet")


def _pool(tmp_path):
    p = PulseNodePool()
    p._cold_dir = str(tmp_path / "cold")
    p._cold_index = {}
    p._cold_index_loaded = True
    p._cold_index_stale = False
    p._cold_buffer_lock = threading.RLock()
    p._lock = threading.RLock()
    p._m208_tomb = {}
    p._m208_tomb_loaded = True
    return p


def test_index_write_is_atomic(tmp_path):
    _write_main(tmp_path)
    _write_cold(tmp_path)
    p = _pool(tmp_path)
    p._rebuild_cold_index()
    ip = tmp_path / "cold.index.json"
    assert ip.exists()
    assert json.loads(ip.read_text(encoding="utf-8")) == p._cold_index
    assert not list(tmp_path.glob("*.tmp"))


def test_index_write_failure_sets_stale(tmp_path, monkeypatch):
    _write_main(tmp_path)
    _write_cold(tmp_path)
    p = _pool(tmp_path)

    def _boom(*a, **k):
        raise OSError("replace boom")

    monkeypatch.setattr(os, "replace", _boom)
    p._rebuild_cold_index()
    assert p._cold_index_stale is True
    assert not list(tmp_path.glob("*.tmp"))


def test_rebuild_file_field_forward_slash(tmp_path):
    _write_main(tmp_path)
    _write_cold(tmp_path)
    p = _pool(tmp_path)
    p._rebuild_cold_index()
    assert len(p._cold_index) == 2
    for v in p._cold_index.values():
        assert "\\" not in v["file"]
        assert v["file"].endswith("/p0.parquet")


def test_mem_light_missing_pid_exits_zero(tmp_path):
    out = tmp_path / "mem.jsonl"
    r = subprocess.run(
        [sys.executable, os.path.join("tools", "xingrui", "mem_light_229.py"),
         "--pid", "999999", "--once", "--out", str(out)],
        cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    assert "Traceback" not in r.stderr
