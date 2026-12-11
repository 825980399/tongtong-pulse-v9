# -*- coding: utf-8 -*-
"""★493.306 刀1/刀2：覆盖补差扩到 organs/+nucleus/，doc 随队。"""
from __future__ import annotations

import json
import os

from organs.brain.PulseCodeLearner import PulseCodeLearner

_SNAP = "tmp/v304p/snap.json"


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def _prog():
    if not os.path.isfile(_SNAP):
        return None
    cp = json.load(open(_SNAP, encoding="utf-8"))["extra_state"]["organ_states"][
        "代码学习"]["code_understanding_progress"]
    return {"pending": [dict(x) for x in cp["pending"]],
            "total_methods": cp.get("total_methods", 0)}


def test_306_scan_candidates_covers_two_trees():
    l = _l()
    cands = l._m306_scan_candidates()
    assert len(cands) > 5000
    roots = {"organs" if "/organs/" in c["file_path"].replace("\\", "/") else
             ("nucleus" if "/nucleus/" in c["file_path"].replace("\\", "/") else "other")
             for c in cands}
    # 493.311 刀2 起根文件也进候选集（other），器官/机制两棵树必须都在
    assert {"organs", "nucleus"} <= roots
    assert any(c["has_doc"] for c in cands)


def test_306_doc_present_and_bounded():
    l = _l()
    cands = l._m306_scan_candidates()
    assert all(len(c["doc"]) <= 200 for c in cands)
    assert sum(1 for c in cands if c["doc"]) / len(cands) >= 0.7


def test_306_backfill_adds_and_is_idempotent():
    prog = _prog()
    if prog is None:
        return
    l = _l()
    l._get_inspector = __import__("nucleus.self_inspector", fromlist=["get_self_inspector"]).get_self_inspector
    cs = l._get_inspector().get_organ_code_structure()
    r1 = l._m300_ensure_organ_coverage(prog, cs)
    assert r1["added"] >= 5000
    assert r1["doc_added"] / max(1, r1["added"]) >= 0.7
    _n = len(prog["pending"])
    r2 = l._m300_ensure_organ_coverage(prog, cs)
    assert r2["added"] == 0 and len(prog["pending"]) == _n
    _new = [x for x in prog["pending"] if "doc" in x]
    assert _new and all(x.get("file_mtime", 0) > 0 for x in _new)
