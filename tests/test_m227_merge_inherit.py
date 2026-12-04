# -*- coding: utf-8 -*-
"""★493.227：合并继承记账列 + 224 小时档取消（不停框批，只读 tmp）。"""
import threading
import time
import types

import config
import nucleus.mnemosyne.PulseNodePool as pool_mod
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseNodePool import PulseNodePool
from organs.body.PulseKidney import PulseKidney
from organs.body.PulseLiver import PulseLiver


def _node(nid, path="/p/q", level="L3", kws=("a", "b"), val="同一段内容",
          sc=0, tv=""):
    n = PulseNode(value=val, keywords=list(kws), space_path=path,
                  evol_level=level, source_organ="t227")
    n.node_id = nid
    n.source_count = sc
    n.template_version = tv
    return n


def _pool(existing):
    p = PulseNodePool.__new__(PulseNodePool)
    p._hot = {existing.node_id: existing}
    p._warm = {}
    p._cold = {}
    p._content_add_total = 0
    p._content_dedup_total = 0
    p._m83_dedup_log_ts = {}
    p._m227a_logged = 0
    return p


def test_1_pool_merge_inherit_source_count():
    ex = _node("node:old", sc=0)
    p = _pool(ex)
    new = _node("node:new", sc=11, tv="v2")
    assert p._try_merge_duplicate(new) is True
    assert ex.source_count == 11
    assert ex.template_version == "v2"


def test_2_pool_merge_never_downgrade():
    ex = _node("node:old2", sc=11, tv="v2")
    p = _pool(ex)
    new = _node("node:new2", sc=3)
    assert p._try_merge_duplicate(new) is True
    assert ex.source_count == 11
    assert ex.template_version == "v2"


def test_3_pool_merge_blank_template_keeps_old():
    ex = _node("node:old3", sc=0, tv="v2")
    p = _pool(ex)
    new = _node("node:new3", sc=5, tv="")
    assert p._try_merge_duplicate(new) is True
    assert ex.source_count == 5
    assert ex.template_version == "v2"


def test_4_liver_l2_merge_inherit():
    ex = _node("node:l2old", path="/p", level="L2", kws=("ka", "kb", "kc", "kd"),
               sc=0, tv="")
    pl = PulseLiver.__new__(PulseLiver)
    pl.node_pool = object()
    pl.info_field = None
    pl.pulse_core = None
    pl.snapshot = None
    pl._last_optimize_time = 0.0
    pl._m227b_logged = 0
    pl._log = lambda *a, **k: None
    pl._m209_note_deleted = lambda nid: None
    pl._kal = types.SimpleNamespace(query_nodes=lambda **k: [ex], remove_node=lambda *a, **k: True)
    new = _node("node:l2new", path="/p", level="L2", kws=("ka", "kb", "kc", "kx"),
                sc=11, tv="v2")
    new2 = _node("node:l2new2", path="/p", level="L2", kws=("ka", "kb", "kc", "kx"))
    _batch = [new] + [new2] * 10   # 本组 11 条源 L1
    assert pl._try_merge_duplicate_l2("/p", _batch, ["ka", "kb", "kc", "kx"],
                                      ["内容"], "p") is True
    assert ex.source_count == 11
    assert ex.template_version == "v2"


def test_5_224_hour_does_not_retrain(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    k = PulseKidney.__new__(PulseKidney)
    k._log = lambda *a, **k: None
    k._m224_last_full_ts = time.time() - 7200
    k._m224_last_retrain_ts = time.time() - 7200
    k._m224_new_samples = 1
    monkeypatch.setattr(threading, "Thread",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应起线程")))
    k._m224_maybe_retrain()   # 不抛


def test_6_224_samples_still_retrain(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    import subprocess
    calls = {"argv": None, "thread": 0}

    class _T:
        def __init__(self, target=None, daemon=None):
            calls["thread"] += 1
            self._t = target

        def start(self):
            if self._t:
                self._t()

    monkeypatch.setattr(threading, "Thread", _T)
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: calls.__setitem__("argv", argv))
    k = PulseKidney.__new__(PulseKidney)
    k._log = lambda *a, **k: None
    k._m224_last_full_ts = time.time() - 7200
    k._m224_new_samples = 500
    k._m224_maybe_retrain()
    assert calls["thread"] == 1
    assert "--apply" in calls["argv"]
    assert "--incremental" not in calls["argv"]


def test_7_merge_logs_debug_only():
    src = open("nucleus/mnemosyne/PulseNodePool.py", encoding="utf-8").read()
    assert "[493.227A]" in src and "_module_logger.debug" in src
    src2 = open("organs/body/PulseLiver.py", encoding="utf-8").read()
    assert "[493.227B]" in src2 and "LogLevel.DEBUG" in src2
