# -*- coding: utf-8 -*-
"""★493.231C：save() 入口 checksum 自愈（R-231-1）。"""
import hashlib
import os
import tempfile

import nucleus.mnemosyne.PulseSnapshot as PSMOD
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

PSMOD._snapshot_path_whitelist_enabled = lambda: False


class _Pool:
    def __init__(self, nodes):
        self.n = list(nodes)

    def get_all(self):
        return list(self.n)

    def get_all_including_evicted(self):
        return list(self.n)


def _exp(n):
    return hashlib.sha256(
        f"{n.node_id}:{n.value}:{n.evol_level}:{n.importance}:{n.version}"
        .encode()).hexdigest()[:16]


def test_save_selfheals_stale_checksum():
    T = tempfile.mkdtemp(prefix="m231c_")
    s = PulseSnapshot(os.path.join(T, "snap.json"))
    s._use_parquet = False
    s.LOGS = []
    s._log = lambda lv, msg, *a: s.LOGS.append(str(msg))
    n = PulseNode(value="当前正文", keywords=["k"], evol_level="L1", source_organ="t")
    n.checksum = "deadbeefdeadbeef"   # 模拟 value 改过但未重算
    s.node_pool = _Pool([n])
    assert s.save(force_full=True) is True
    assert n.checksum == _exp(n)
    assert any("[493.231C] checksum自愈=1" in m for m in s.LOGS), s.LOGS


def test_changed_nodes_sees_healed_node():
    s = PulseSnapshot.__new__(PulseSnapshot)
    n = PulseNode(value="变了", keywords=["k"], evol_level="L1")
    n.checksum = "0000000000000000"
    s._last_saved_checksum = "x"
    s._last_saved_ids = set()
    s._last_saved_nodes_map = {n.node_id: "0000000000000000"}
    s._m67_incremental_log_enabled = lambda: False
    s._logger = None
    s._log = lambda *a, **k: None
    # 直接复用自愈后的判定：模拟 save 前的重算
    n.checksum = _exp(n)
    changed, ids = s._get_changed_nodes([n])
    assert n in changed and n.node_id in ids
