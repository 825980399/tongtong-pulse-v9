# -*- coding: utf-8 -*-
"""★493.199A：合法缩容放行（185A-1/187A-1 协同）。"""
import os
import sys
import tempfile
import time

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
    T = tempfile.mkdtemp(prefix="m199_")
    s = PulseSnapshot(os.path.join(T, "snap.json"))
    s._use_parquet = True
    s.LOGS = []
    s._log = lambda lv, msg: s.LOGS.append(str(msg))
    return T, s


def _nodes(n, tag="v"):
    return [PulseNode(value="%s-%d 缩容验证" % (tag, i), keywords=["k"], source_organ="t199",
                      evol_level=("L1", "L2", "L3")[i % 3]) for i in range(n)]


def _rows(s, T):
    return s._parquet_health(os.path.join(T, "parquet"))["rows"]


def _prime(T, s, n=150):
    s.node_pool = _Pool(_nodes(n))
    s._save_parquet_locked()
    s._save_parquet_locked()


def test_1_legal_shrink_allows_rotation():
    T, s = _mk()
    _prime(T, s)
    assert _rows(s, T) == 150
    s.node_pool = _Pool(_nodes(100, "x"))
    s.mark_legal_shrink(100)
    assert s._save_parquet_locked() is True
    assert _rows(s, T) == 100
    assert any("[493.199] 合法缩容放行" in m for m in s.LOGS), s.LOGS
    assert s._m199_legal_shrink is None


def test_2_expired_mark_still_blocks():
    T, s = _mk()
    _prime(T, s)
    s.node_pool = _Pool(_nodes(100, "x"))
    s.mark_legal_shrink(100, window_sec=-1)
    s._save_parquet_locked()
    assert _rows(s, T) == 150
    assert s._m199_legal_shrink is None
    assert any("[493.187A-1] 骤降" in m for m in s.LOGS)


def test_3_below_tolerance_still_blocks():
    T, s = _mk()
    _prime(T, s)
    s.node_pool = _Pool(_nodes(100, "x"))
    s.mark_legal_shrink(200)          # 100 < 200*0.98
    s._save_parquet_locked()
    assert _rows(s, T) == 150
    assert s._m199_legal_shrink is not None


def test_4_without_mark_blocks():
    T, s = _mk()
    _prime(T, s)
    s.node_pool = _Pool(_nodes(100, "x"))
    s._save_parquet_locked()
    assert _rows(s, T) == 150
    assert not any("[493.199]" in m for m in s.LOGS)


def test_5_mark_consumed_once():
    T, s = _mk()
    _prime(T, s)
    s.node_pool = _Pool(_nodes(100, "x"))
    s.mark_legal_shrink(100)
    s._save_parquet_locked()
    assert _rows(s, T) == 100
    assert s._m199_legal_shrink is None
    # 第二次骤降（50）无标记 ⇒ 仍拦截
    s.node_pool = _Pool(_nodes(50, "y"))
    s._save_parquet_locked()
    assert _rows(s, T) == 100
