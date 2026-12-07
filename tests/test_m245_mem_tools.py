# -*- coding: utf-8 -*-
"""★493.245：外部采样 v2 + 文件触发面。"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools", "xingrui"))

import mem_light_229 as ml  # noqa: E402
import nucleus.m365_mem_attribution as m365  # noqa: E402
import nucleus.observability.mem_probe_request as mpr  # noqa: E402


def test_follow_resolves_latest_main_py():
    procs = [
        {"pid": 1, "name": "python312.exe", "cmdline": ["python312", "-m", "sidecar"],
         "cwd": ROOT, "create_time": 300},
        {"pid": 2, "name": "python.exe", "cmdline": ["python", "main.py"],
         "cwd": ROOT, "create_time": 100},
        {"pid": 3, "name": "python.exe", "cmdline": ["python", "main.py", "--boot"],
         "cwd": ROOT, "create_time": 200},
        {"pid": 4, "name": "python.exe", "cmdline": ["python", "other.py"],
         "cwd": ROOT, "create_time": 400},
        {"pid": 5, "name": "python.exe", "cmdline": ["python", "main.py"],
         "cwd": os.path.join(ROOT, ".."), "create_time": 500},
    ]
    assert ml._resolve_main_pid(procs) == 3


def test_gap_detected():
    assert ml._should_gap(1000.0, 600.0, 60.0) is True
    assert ml._should_gap(1000.0, 900.0, 60.0) is False


def test_slope_linear():
    pts = [(i * 60.0, 100.0 + 2.0 * i) for i in range(30)]
    assert abs(ml._slope_mb_per_min(pts) - 2.0) < 0.05


def test_rotation(tmp_path):
    p = tmp_path / "mem.jsonl"
    p.write_text('{"a":1}\n' * 10, encoding="utf-8")
    assert ml._rotate_if_needed(str(p), max_bytes=10) is True
    assert (tmp_path / "mem.jsonl.1").exists()
    assert p.exists() and p.stat().st_size == 0


def test_poll_once_idempotent(tmp_path, monkeypatch):
    req = tmp_path / "req.json"
    res = tmp_path / "res.json"
    monkeypatch.setattr(mpr, "_REQ", str(req))
    monkeypatch.setattr(mpr, "_RES", str(res))
    monkeypatch.setattr(mpr, "_DONE", str(req) + ".done")
    calls = []

    def _fake_start(**k):
        calls.append(k)
        return {"ok": True, "pid": 1, "out": "x", "samples": 0}

    monkeypatch.setattr(m365, "start", _fake_start)
    req.write_text(json.dumps({"action": "start", "duration": 10}), encoding="utf-8")
    r1 = mpr.poll_once()
    r2 = mpr.poll_once()
    assert len(calls) == 1
    assert r1 and r1["ok"] is True
    assert r2 is None
    assert res.exists()
    assert (tmp_path / "req.json.done").exists()
