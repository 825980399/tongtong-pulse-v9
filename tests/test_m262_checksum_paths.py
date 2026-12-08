# -*- coding: utf-8 -*-
"""★493.262：5 条 checksum 路径自检（value/importance/version/evol_level/新增）。"""
import hashlib

from nucleus.mnemosyne.PulseNode import PulseNode


def _ck(n):
    return hashlib.sha256(
        f"{n.node_id}:{n.value}:{n.evol_level}:{n.importance}:{n.version}".encode()
    ).hexdigest()[:16]


def test_value_recompute():
    n = PulseNode(value="a")
    n.value = "b"
    n._update_checksum()
    assert n.checksum == _ck(n)


def test_importance_recompute():
    n = PulseNode(value="a")
    n.importance = PulseNode.IMPORTANCE_C
    n._update_checksum()
    assert n.checksum == _ck(n)


def test_version_recompute():
    n = PulseNode(value="a")
    n.version = str(int(getattr(n, "version", 0) or 0) + 1)
    n._update_checksum()
    assert n.checksum == _ck(n)


def test_evol_level_recompute():
    n = PulseNode(value="a")
    n.evol_level = PulseNode.EVOL_L2
    n._update_checksum()
    assert n.checksum == _ck(n)


def test_new_node_checksum():
    n = PulseNode(value="new-node")
    assert n.checksum and n.checksum == _ck(n)
