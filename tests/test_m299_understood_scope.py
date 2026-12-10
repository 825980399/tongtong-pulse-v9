# -*- coding: utf-8 -*-
"""★493.299 刀2/刀3b：max 退役、limit 放开、saved_by 诊断。"""
from __future__ import annotations

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

_SRC = "organs/brain/PulseCodeLearner.py"


def _src_text():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_299_no_max_assignments():
    s = _src_text()
    assert "max(_snapshot_understood" not in s
    assert "max(_restored_understood" not in s
    assert "max(_mem" not in s


def test_299_no_limit_5000_on_self_understanding_queries():
    s = _src_text()
    assert 'space_path_prefix="/自我理解/代码", limit=5000' not in s


def _node(nid):
    n = PulseNode(value="x", keywords=["k"], space_path="/x", evol_level="L1", source_organ="P")
    n.node_id = nid
    n._update_checksum()
    return n


def test_299_saved_by_incremental_warns_when_dirty_cleared():
    snap = PulseSnapshot.__new__(PulseSnapshot)
    logs = []
    snap._log = lambda lv, msg, **k: logs.append(str(msg))
    n = _node("node:a")
    n.edges_dirty = True
    snap._update_saved_nodes_map([n], saved_by="incremental")
    assert n.edges_dirty is False
    assert any("edges_dirty" in x for x in logs), logs


def test_299_saved_by_parquet_does_not_warn():
    snap = PulseSnapshot.__new__(PulseSnapshot)
    logs = []
    snap._log = lambda lv, msg, **k: logs.append(str(msg))
    n = _node("node:a")
    n.edges_dirty = True
    snap._update_saved_nodes_map([n], saved_by="parquet")
    assert n.edges_dirty is False
    assert logs == []
