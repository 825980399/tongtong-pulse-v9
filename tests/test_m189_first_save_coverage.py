# -*- coding: utf-8 -*-
"""★493.189A：首存冷召回覆盖回归（blanked 空壳不得占住冷存 id）。"""
import json
import os

from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool


def _node(nid, value="正文"):
    n = PulseNode(value=value, keywords=["k"], source_organ="t189", evol_level="L1")
    n.node_id = nid
    return n


def _bare_pool(tmp_path, mem, recall_map, write_index=None):
    p = object.__new__(PulseNodePool)
    p._cold_storage_enabled = True
    p._cold_dir = str(tmp_path / "cold")
    os.makedirs(p._cold_dir, exist_ok=True)
    p._cold_evicted = set()
    p._hot, p._warm, p._cold = {}, {}, {}
    if write_index is not None:
        with open(tmp_path / "cold.index.json", "w", encoding="utf-8") as f:
            json.dump({i: {"f": "x"} for i in write_index}, f)
    p.get_all = lambda: list(mem)
    p._m70_batch_materialize = lambda xs: list(xs)
    p.recall_cold_nodes_batch = (
        lambda ids, consume=False: [recall_map[i] for i in ids if i in recall_map])
    return p


def test_blanked_shell_not_blocking_cold_recall(tmp_path):
    """内存 3（1 条 blanked）+ cold.index 5 → 结果 5 条且无空正文。"""
    mem = [_node("node:a"), _node("node:b", ""), _node("node:c")]
    mem[1]._m70_blanked = True
    recall = {i: _node(i, "冷存正文-" + i) for i in ("node:b", "node:d", "node:e")}
    p = _bare_pool(tmp_path, mem, recall, write_index=["node:a", "node:b", "node:c",
                                                       "node:d", "node:e"])
    out = p.get_all_including_evicted()
    ids = sorted(n.node_id for n in out)
    assert len(out) == 5, ids
    assert ids == ["node:a", "node:b", "node:c", "node:d", "node:e"]
    assert all(str(n.value).strip() for n in out), [(n.node_id, n.value) for n in out]


def test_no_cold_index_falls_back_to_cold_evicted(tmp_path):
    """cold.index 缺失 ⇒ 回退 _cold_evicted 路径（行为不变）。"""
    recall = {"node:x": _node("node:x", "冷存x")}
    p = _bare_pool(tmp_path, [], recall, write_index=None)
    p._cold_evicted = {"node:x"}
    out = p.get_all_including_evicted()
    assert len(out) == 1 and out[0].node_id == "node:x"
