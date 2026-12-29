# -*- coding: utf-8 -*-
"""★493.472 A196 WP3/WP4 单测（全部 tmp_path，不写生产 data/logs）。"""
from __future__ import annotations

import json
import logging
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.self_inspector import SelfInspector
from nucleus.self_index.store import SelfIndexStore


def _si(tmp_path):
    si = object.__new__(SelfInspector)
    si._project_root = str(tmp_path)
    return si


def test_wp3_baseline_write_read_atomic_and_corrupt(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(config, "ENABLE_M49470_GOD_BASELINE_GUARD", True)
    monkeypatch.setattr(config, "M49470_GOD_BASELINE_MONOTONIC", False)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    si = _si(tmp_path)
    p = str(tmp_path / "data" / "baseline.json")
    data = {"a.py": {"loc": 10, "branches": 2}}
    si._si_write_god_baseline(p, data)
    assert json.load(open(p, encoding="utf-8")) == data
    assert si._si_read_god_baseline(p) == data
    # 截半损坏：读侧归档 + WARNING + 返回 None，不覆盖原文件
    with open(p, "w", encoding="utf-8") as f:
        f.write('{"a.py": {"loc": 10')
    bad_before = open(p, encoding="utf-8").read()
    mtime_before = os.path.getmtime(p)
    with caplog.at_level(logging.WARNING):
        got = si._si_read_god_baseline(p)
    assert got is None
    assert open(p, encoding="utf-8").read() == bad_before
    assert os.path.getmtime(p) == mtime_before
    arch = list((tmp_path / "data" / "corrupted").glob("baseline.json.*.corrupt"))
    assert len(arch) == 1 and arch[0].read_text(encoding="utf-8") == bad_before
    # 调用侧拿到 None 时跳过回写（mtime 不变即未覆盖）


def test_wp3_monotonic_and_switch_off(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49470_GOD_BASELINE_GUARD", True)
    monkeypatch.setattr(config, "M49470_GOD_BASELINE_MONOTONIC", True)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    si = _si(tmp_path)
    p = str(tmp_path / "data" / "base_mono.json")
    si._si_write_god_baseline(p, {"f.py": {"loc": 100, "branches": 10}})
    si._si_write_god_baseline(p, {"f.py": {"loc": 80, "branches": 9}})
    cur = json.load(open(p, encoding="utf-8"))
    assert cur["f.py"]["loc"] == 100 and cur["f.py"]["branches"] == 10
    assert si.god_baseline_status().get("degraded") is True
    si._si_write_god_baseline(p, {"f.py": {"loc": 120, "branches": 12}})
    cur2 = json.load(open(p, encoding="utf-8"))
    assert cur2["f.py"]["loc"] == 120
    # 连续 3 轮：不单调下降
    for val in (130, 125, 140):
        si._si_write_god_baseline(p, {"f.py": {"loc": val, "branches": 10}})
    assert json.load(open(p, encoding="utf-8"))["f.py"]["loc"] == 140
    # 单调关闭：旧覆盖语义
    monkeypatch.setattr(config, "M49470_GOD_BASELINE_MONOTONIC", False)
    si._si_write_god_baseline(p, {"f.py": {"loc": 50, "branches": 5}})
    assert json.load(open(p, encoding="utf-8"))["f.py"]["loc"] == 50
    # guard 关闭：旧路径（损坏返回 {}，不归档）
    monkeypatch.setattr(config, "ENABLE_M49470_GOD_BASELINE_GUARD", False)
    p2 = str(tmp_path / "data" / "base_off.json")
    with open(p2, "w", encoding="utf-8") as f:
        f.write("{bad")
    assert si._si_read_god_baseline(p2) == {}
    assert not list((tmp_path / "data" / "corrupted").glob("base_off.json.*"))


def test_wp4_self_index_atomic_save_load_and_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49470_SELF_INDEX_ATOMIC", True)
    monkeypatch.setattr(config, "M49470_ATOMIC_FSYNC", False)
    st = SelfIndexStore(root=str(tmp_path / "si"))
    idx = {"version": "v1", "organs": [1], "events": [2], "intents": [3],
           "components": [4], "generated_at": "t"}
    path = st.save(index=idx)
    assert os.path.isfile(path)
    assert st.load() == idx
    st._dump("module_graph", {"x": 1})
    assert json.load(open(tmp_path / "si" / "module_graph.json", encoding="utf-8")) == {"x": 1}
    # load 后立即 save 不撞 WinError 32
    assert st.load() is not None
    st.save(index=idx)
    assert not list((tmp_path / "si").glob("*.tmp*"))
    # save 中途异常：旧文件仍完整（不半写）
    import nucleus.data.atomic_io as AIO
    _orig = AIO.atomic_write_json
    monkeypatch.setattr(AIO, "atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("mid-save boom")))
    with pytest.raises(Exception):
        st.save(index={**idx, "organs": [999]})
    monkeypatch.setattr(AIO, "atomic_write_json", _orig)
    assert st.load() == idx
    # 开关关：旧路径（不走 atomic_io）
    monkeypatch.setattr(config, "ENABLE_M49470_SELF_INDEX_ATOMIC", False)
    monkeypatch.setattr(AIO, "atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("off 不应走原子写")))
    idx2 = {**idx, "organs": [7]}
    assert st.save(index=idx2)
    assert st.load() == idx2
