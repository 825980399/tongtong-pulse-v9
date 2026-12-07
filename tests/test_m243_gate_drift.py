# -*- coding: utf-8 -*-
"""★493.243：S4 冷索引门禁的 drift 短路 / --strict / --snapshot。"""
import json
import os
import sys
import time

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools", "ci"))
import check_cold_index_relational as s4  # noqa: E402


def _fixture(cold_dir, extra=False, drift=False):
    """在 tmp 里造 cold_dir/ + cold_dir.index.json + cold_dir.tombstone.json。"""
    cold_dir.mkdir()
    pq.write_table(pa.table({"node_id": ["node:a"], "evol_level": ["L1"]}),
                   cold_dir / "p0.parquet")
    idx = {"node:a": {"file": "x", "rg": 0, "offset": 0, "level": "L1"}}
    if extra:
        idx["node:extra"] = {"file": "x", "rg": 0, "offset": 1, "level": "L1"}
    idx_path = cold_dir.parent / (cold_dir.name + ".index.json")
    tomb_path = cold_dir.parent / (cold_dir.name + ".tombstone.json")
    idx_path.write_text(json.dumps(idx), encoding="utf-8")
    tomb_path.write_text("{}", encoding="utf-8")
    now = time.time()
    if drift:
        os.utime(idx_path, (now - 30, now - 30))
        os.utime(cold_dir / "p0.parquet", (now, now))
        os.utime(tomb_path, (now, now))
    else:
        for p in (idx_path, cold_dir / "p0.parquet", tomb_path):
            os.utime(p, (now, now))
    return cold_dir


def _run(argv):
    return s4.main(["check_cold_index_relational.py"] + argv)


def test_drift_skips_by_default(tmp_path, capsys):
    cold = _fixture(tmp_path / "cold", extra=True, drift=True)
    rc = _run(["--cold-dir", str(cold)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "SKIP(drift)" in out and "索引 mtime=" in out


def test_drift_strict_fails(tmp_path, capsys):
    cold = _fixture(tmp_path / "cold", extra=True, drift=True)
    rc = _run(["--cold-dir", str(cold), "--strict"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "node:extra" in out


def test_no_drift_passes(tmp_path, capsys):
    cold = _fixture(tmp_path / "cold", extra=False, drift=False)
    rc = _run(["--cold-dir", str(cold)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "PASS" in out


def test_no_drift_extra_id_fails(tmp_path, capsys):
    cold = _fixture(tmp_path / "cold", extra=True, drift=False)
    rc = _run(["--cold-dir", str(cold)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "node:extra" in out


def test_snapshot_forces_strict_and_excludes_cold_dir(tmp_path, capsys):
    snap_bad = _fixture(tmp_path / "snap_bad", extra=True, drift=True)
    rc = _run(["--snapshot", str(snap_bad)])
    assert rc == 1
    assert "node:extra" in capsys.readouterr().out

    snap_ok = _fixture(tmp_path / "snap_ok", extra=False, drift=True)
    rc = _run(["--snapshot", str(snap_ok)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "PASS" in out

    rc = _run(["--snapshot", str(snap_ok), "--cold-dir", str(snap_ok)])
    assert rc == 2
    assert "参数互斥" in capsys.readouterr().out
