# -*- coding: utf-8 -*-
"""★493.297 刀2：7a 扩到冷索引/冷驱逐/L4（四池命中）。"""
from __future__ import annotations

import hashlib

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _gate_pool():
    p = PulseNodePool.__new__(PulseNodePool)
    p._hot, p._warm, p._cold, p._instinct = {}, {}, {}, {}
    p._cold_index = {}
    p._cold_evicted = set()
    p._m208_tomb = {}
    p._m208_tomb_loaded = True
    p._m208_flush_tombstone = lambda force=False: None
    p._m295_self_healed = 0
    p._m294_blocked_replay = 0
    p._m294_revived = 0
    p._m294_blocked_samples = []
    return p


def _val(): return "[自我理解·PulseA.foo] 功能: x。参数: a。"
def _chash(v): return hashlib.sha1(str(v).encode("utf-8")).hexdigest()[:16]


def _node(nid, val):
    n = PulseNode(value=val, keywords=["k"], space_path="/x", evol_level="L1", source_organ="PulseA")
    n.node_id = nid
    return n


def _tomb(p, nid, val):
    p._m208_tomb[nid] = {"ts": 1, "reason": "m198_purge", "chash": _chash(val)}


def test_297_gate_self_heals_when_alive_in_cold_index():
    p = _gate_pool(); v = _val(); _tomb(p, "node:a", v)
    p._cold_index["node:a"] = {"level": "L1"}
    assert p._m294_replay_gate(_node("node:a", v)) is False
    assert "node:a" not in p._m208_tomb and p._m295_self_healed == 1


def test_297_gate_self_heals_when_cold_evicted():
    p = _gate_pool(); v = _val(); _tomb(p, "node:b", v)
    p._cold_evicted.add("node:b")
    assert p._m294_replay_gate(_node("node:b", v)) is False
    assert "node:b" not in p._m208_tomb and p._m295_self_healed == 1


def test_297_gate_self_heals_when_in_instinct():
    p = _gate_pool(); v = _val(); _tomb(p, "node:c", v)
    p._instinct["node:c"] = _node("node:c", v)
    assert p._m294_replay_gate(_node("node:c", v)) is False
    assert "node:c" not in p._m208_tomb and p._m295_self_healed == 1


def test_297_gate_still_blocks_when_truly_gone():
    p = _gate_pool(); v = _val(); _tomb(p, "node:d", v)
    assert p._m294_replay_gate(_node("node:d", v)) is True
    assert p._m294_blocked_replay == 1
