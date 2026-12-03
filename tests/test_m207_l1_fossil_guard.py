# -*- coding: utf-8 -*-
"""★493.207：L1 化石三层护栏 + 融合残渣真删 + R7/R8 下线。"""
import json
import os
import time
import types

import organs.body.PulseKidney as kd_mod
from organs.body.PulseKidney import PulseKidney


class _KAL:
    def __init__(self, nodes):
        self.nodes = list(nodes)
        self.removed = []
        self.upgraded = []

    def count(self):
        return len(self.nodes)

    def get_all_including_evicted(self):
        return list(self.nodes)

    def remove_node(self, nid, **kw):
        self.removed.append((nid, kw))
        return True

    def upgrade_node_level(self, nid, lv):
        self.upgraded.append((nid, lv))


def _node(nid, *, lv="L1", path="/自我理解/消化知识", imp="C", trust=50.0, act=0,
          age_days=100.0, state="active", eph=False, value="正文", organ="肝"):
    return types.SimpleNamespace(
        node_id=nid, evol_level=lv, space_path=path, importance=imp,
        trust_score=trust, activation_count=act, state=state, ephemeral=eph,
        value=value, source_organ=organ,
        created_at=time.time() - age_days * 86400.0,
        frequency_signature=0.0,
    )


def _kidney(nodes):
    k = PulseKidney.__new__(PulseKidney)
    k.node_pool = object()
    k._kal = _KAL(nodes)
    k.knowledge_tree = None
    k.l1_max_age_days = 30.0
    k.l2_downgrade_age_days = 90.0
    k.pressure_threshold = 100000.0
    k._active_forget_enabled = False
    k._forget_candidates = {}
    k._biased_branches = []
    k._purge_check_count = 0
    k._total_purged = 0
    k._total_downgraded = 0
    k.EMITTED = []
    k.LOGS = []
    k._log = lambda lv, msg: k.LOGS.append(str(msg))
    k._emit = lambda ev, payload, **kw: k.EMITTED.append(payload)
    k._detect_bias = lambda all_nodes: None
    k._active_forget_scan = lambda all_nodes: None
    k._get_context_snapshot = lambda: {}
    k._m207_is_core_doc = lambda n: PulseKidney._m207_is_core_doc(k, n)
    k._m207_purge_fusion_debris = lambda: 0
    return k


def _run(k):
    return PulseKidney._on_purge_check(k, {})


def test_1_guard1_high_trust_high_act_exempt():
    k = _kidney([_node("node:g1", path="/自我理解/消化知识", trust=60.0, act=5, age_days=100)])
    _run(k)
    assert not k._kal.removed
    assert k.EMITTED[-1]["l1_guard_exempt"] == 1


def test_2_guard2_core_doc_exempt():
    k = _kidney([_node("node:g2", path="/自我/架构/BLUEPRINT_CONSTITUTION",
                       trust=45.0, act=1, age_days=100)])
    _run(k)
    assert not k._kal.removed
    assert k.EMITTED[-1]["l1_guard_exempt"] == 1


def test_3_guard3_frozen_not_deleted(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    k = _kidney([_node("node:f1", path="/自我理解/消化知识", trust=55.0, act=1, age_days=100)])
    _run(k)
    assert not k._kal.removed
    assert k.EMITTED[-1]["l1_frozen"] == 1
    _p = os.path.join("data", "reports", "l1_fossil", "frozen_latest.json")
    assert os.path.exists(_p)
    assert json.load(open(_p, encoding="utf-8"))["count"] == 1


def test_4_low_trust_still_deleted():
    k = _kidney([_node("node:d1", path="/自我理解/消化知识", trust=44.0, act=0, age_days=100)])
    _run(k)
    assert k._kal.removed and k._kal.removed[0][0] == "node:d1"
    # ★493.211A：主淘汰改为穿死（purge_cold_index=True）
    assert k._kal.removed[0][1].get("purge_cold_index") is True


def test_5_fusion_debris_purged_with_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    n = _node("node:dbg", path="/综合/某分支", value="短摘要（由 30 条认知融合而成）",
              trust=40.0, age_days=40)
    k = _kidney([n])
    k._m207_is_fusion_debris = lambda x: PulseKidney._m207_is_fusion_debris(k, x)
    k._m207_purge_fusion_debris = lambda: PulseKidney._m207_purge_fusion_debris(k)
    got = k._m207_purge_fusion_debris()
    assert got == 1
    assert k._kal.removed and k._kal.removed[0][1].get("purge_cold_index") is True
    _b = os.path.join("data", "reports", "l1_fossil")
    _files = [f for f in os.listdir(_b) if f.startswith("fusion_debris_deleted_")]
    assert _files
    _lines = [l for l in open(os.path.join(_b, _files[0]), encoding="utf-8") if l.strip()]
    assert len(_lines) == 1


def test_6_backup_failure_aborts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    n = _node("node:dbg2", path="/综合/x", value="短摘要（由 20 条认知融合而成）",
              trust=40.0, age_days=40)
    k = _kidney([n])
    k._m207_is_fusion_debris = lambda x: PulseKidney._m207_is_fusion_debris(k, x)
    k._m207_purge_fusion_debris = lambda: PulseKidney._m207_purge_fusion_debris(k)

    _real_open = open

    def _bad_open(file, *a, **kw):
        if "fusion_debris_deleted_" in str(file):
            raise OSError("disk full")
        return _real_open(file, *a, **kw)
    monkeypatch.setattr("builtins.open", _bad_open)
    assert k._m207_purge_fusion_debris() == 0
    assert not k._kal.removed


def test_7_r7_r8_offline():
    # R7 专属（质量分低、trust 80、act 5、imp=A）与 R8 专属（代码路径 imp=A act1 age90）都不应被删
    k = _kidney([
        _node("node:r7", path="/自我理解/其他", imp="A", trust=80.0, act=5, age_days=40,
              value=""),
        _node("node:r8", path="/自我理解/代码/职责", imp="A", trust=60.0, act=1, age_days=90),
    ])
    _run(k)
    assert not k._kal.removed, k._kal.removed
