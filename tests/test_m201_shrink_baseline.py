# -*- coding: utf-8 -*-
"""★493.201：骤降保护基准 = 正式目录（prev 仅兜底）+ 丢弃日志口径。"""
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


def _mk():
    T = tempfile.mkdtemp(prefix="m201_")
    s = PulseSnapshot(os.path.join(T, "snap.json"))
    s._use_parquet = True
    s.LOGS = []
    s._log = lambda lv, msg: s.LOGS.append(str(msg))
    return T, s


def _nodes(n):
    return [PulseNode(value="v%d 基准验证" % i, keywords=["k"], source_organ="t201",
                      evol_level=("L1", "L2", "L3")[i % 3]) for i in range(n)]


def test_1_baseline_is_live_not_prev():
    """正式 150 / prev 200 / 本次 151 ⇒ 以正式为基准，不触发骤降。"""
    T, s = _mk()
    live, prev = s.parquet_dir, os.path.join(T, "parquet_prev")
    os.makedirs(live, exist_ok=True)

    def _health(d):
        _r = 150 if os.path.normpath(d) == os.path.normpath(live) else 200
        return {"ok": True, "files": 1, "rows": _r, "bad": [], "reason": ""}
    s._parquet_health = _health
    s.node_pool = _Pool(_nodes(151))
    assert s._save_parquet_locked() is True
    assert not any("[493.185A-1]" in m for m in s.LOGS), s.LOGS
    assert not any("[493.187A-1]" in m for m in s.LOGS), s.LOGS


def test_2_live_unreadable_falls_back_to_prev():
    """正式不可读、prev 150、本次 140（<95%）⇒ 回退 prev 并触发 185A-1。"""
    T, s = _mk()
    live, prev = s.parquet_dir, os.path.join(T, "parquet_prev")
    os.makedirs(live, exist_ok=True)
    os.makedirs(prev, exist_ok=True)

    def _health(d):
        if os.path.normpath(d) == os.path.normpath(live):
            return {"ok": False, "files": 0, "rows": 0, "bad": [], "reason": "坏"}
        return {"ok": True, "files": 1, "rows": 150, "bad": [], "reason": ""}
    s._parquet_health = _health
    s.node_pool = _Pool(_nodes(140))
    assert s._save_parquet_locked() is False
    assert any("[493.185A-1] 节点数骤降 150 → 140" in m for m in s.LOGS), s.LOGS
    assert any("[493.187A-1]" in m for m in s.LOGS), s.LOGS


def test_3_discard_no_full_save_log():
    """丢弃路径：不打「全量保存完成」，改打「保存未落盘」，且返回 False。"""
    T, s = _mk()
    live, prev = s.parquet_dir, os.path.join(T, "parquet_prev")
    os.makedirs(live, exist_ok=True)
    os.makedirs(prev, exist_ok=True)

    def _health(d):
        if os.path.normpath(d) == os.path.normpath(live):
            return {"ok": False, "files": 0, "rows": 0, "bad": [], "reason": "坏"}
        return {"ok": True, "files": 1, "rows": 150, "bad": [], "reason": ""}
    s._parquet_health = _health
    s.node_pool = _Pool(_nodes(140))
    assert s._save_parquet_locked() is False
    assert not any("全量保存完成" in m for m in s.LOGS), s.LOGS
