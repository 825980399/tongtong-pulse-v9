# -*- coding: utf-8 -*-
"""★493.224：P0 知识质量判别器（开关/shadow/schema/dry-run/特征/回退）。"""
import os
import sys
import types

sys.path.insert(0, r"d://xinrenlei//tongtong-pulse-v9//tools")

import config
import nucleus.knowledge.quality_discriminator as qd
from organs.body.PulseKidney import PulseKidney


class _Stub:
    def predict_proba(self, X):
        _n = len(X)
        return [[0.1, 0.9] for _ in range(_n)]


def _node(nid, trust=50.0, flag="clean"):
    return types.SimpleNamespace(node_id=nid, trust_score=trust, abstraction=0.5,
                                 frequency_signature="x", hebbian_weight=0.0,
                                 activation_count=1, cooccurrence_count=0,
                                 conflict_count=0, importance="C", source_organ="肾",
                                 evol_level="L1", space_path="/a/b", value="正文",
                                 keywords=["k"], created_at=0, last_activated=0,
                                 ephemeral=False, instinct=False, quality_flag=flag)


def _kidney():
    k = PulseKidney.__new__(PulseKidney)
    k.LOGS = []
    k._log = lambda lv, msg, *a: k.LOGS.append(str(msg))
    return k


def test_1_switch_off_no_op(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", False)
    k = _kidney()
    k._m224_shadow_pass([], [_node("node:a")])
    assert not k.LOGS
    assert not hasattr(k, "_m224_sample_count")


def test_2_shadow_only_record_not_execute(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODE", "shadow_only")
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODEL_PATH", "dummy.pkl")
    monkeypatch.setattr(qd, "load_model", lambda p: _Stub())
    k = _kidney()
    k._m224_maybe_retrain = lambda: None
    k._m224_shadow_pass([], [_node("node:x", trust=10), _node("node:y", trust=90)])
    assert any("[493.224B] shadow" in m for m in k.LOGS), k.LOGS
    assert len(k._last_shadow224) == 2


def test_3_output_schema():
    out = qd.score_nodes([_node("node:z", trust=10)], _Stub())
    assert set(out[0]) == {"node_id", "suspect_score", "reasons"}
    assert 0.0 <= out[0]["suspect_score"] <= 1.0


def test_4_trainer_dry_run_no_files(tmp_path, monkeypatch):
    import m224_p0_train as tr
    nodes = []
    for i in range(20):
        n = _node("node:%d" % i, trust=(10 if i < 10 else 90))
        n.created_at = 0
        if i >= 10:
            n.importance = "A"
            n.activation_count = 5
        nodes.append(n)
    monkeypatch.setattr(tr, "_nodes", lambda: nodes)
    monkeypatch.setattr(tr, "MODEL", str(tmp_path / "m.pkl"))
    monkeypatch.setattr(tr, "VERSIONS", str(tmp_path / "v.json"))
    monkeypatch.setattr(tr, "AB", str(tmp_path / "ab.json"))
    assert tr.main([]) == 0
    assert not (tmp_path / "m.pkl").exists()
    assert not (tmp_path / "v.json").exists()


def test_5_features_robust():
    f = qd.extract_features(types.SimpleNamespace())
    assert set(f) == set(qd.FEATURE_NAMES)
    assert qd.extract_features({})["trust_score"] == 50.0


def test_6_missing_model_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODE", "shadow_only")
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODEL_PATH", str(tmp_path / "nope.pkl"))
    k = _kidney()
    k._m224_shadow_pass([], [_node("node:q")])   # 不抛
    assert any("[493.224D]" in m for m in k.LOGS), k.LOGS
