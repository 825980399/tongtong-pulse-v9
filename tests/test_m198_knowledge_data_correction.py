# -*- coding: utf-8 -*-
"""★493.198B：knowledge_data_correction 非代码 issue 通道。"""
import types

from nucleus.InsightBoard import InsightBoard
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Board:
    def __init__(self):
        self.posts = []

    def post(self, **kw):
        self.posts.append(kw)
        return "insight-id"


def _iw():
    s = object.__new__(PulseInnerWorld)
    s._insight_board = _Board()
    s._log = lambda *a, **k: None
    s._m198_correction_pairs = {}
    return s


def _node(nid, path="/x", organ="PulseLiver"):
    return types.SimpleNamespace(node_id=nid, space_path=path, source_organ=organ)


def test_1_three_conflict_types():
    s = _iw()
    a, b = _node("node:a"), _node("node:b")
    r1 = s._m198_emit_data_correction(a, b, "12", "34")
    r2 = s._m198_emit_data_correction(_node("node:c"), _node("node:d", path="/y"),
                                      "甲", "乙")
    r3 = s._m198_emit_data_correction(_node("node:e"), _node("node:f"),
                                      "语义甲", "语义乙")
    assert r1["conflict_type"] == "numeric" and r1["action"] == "merge"
    assert r2["conflict_type"] == "path" and r2["action"] == "downgrade_trust"
    assert r3["conflict_type"] == "semantic" and r3["action"] == "review"
    assert len(s._insight_board.posts) == 3
    assert all(p["insight_type"] == "knowledge_data_correction"
               for p in s._insight_board.posts)


def test_2_same_pair_dedup_reversed():
    s = _iw()
    a, b = _node("node:a"), _node("node:b")
    r1 = s._m198_emit_data_correction(a, b, "1", "2")
    r2 = s._m198_emit_data_correction(b, a, "2", "1")
    assert r1.get("skipped") is not True
    assert r2.get("skipped") is True
    assert len(s._insight_board.posts) == 1


def test_3_resolved_not_alerted():
    s = _iw()
    a, b = _node("node:a"), _node("node:b")
    s._m198_emit_data_correction(a, b, "1", "2")
    _key = PulseInnerWorld._m198_pair_key("node:a", "node:b")
    s._m198_correction_pairs[_key]["resolved"] = True
    r = s._m198_emit_data_correction(a, b, "1", "2")
    assert r.get("skipped") is True
    assert len(s._insight_board.posts) == 1


def test_4_no_provenance_never_code_patch():
    s = _iw()
    r = s._m198_emit_data_correction(_node("node:a"), _node("node:b"), "1", "2")
    assert r["mapping_unavailable"] is True
    assert "code_patch" not in r["action"]
    assert r["confidence"] == 0.75


def test_5_ttl_unchanged_and_new_type():
    b = InsightBoard()
    assert b._ttl_config["knowledge_contradiction"] == 21600
    assert b._ttl_config["knowledge_data_correction"] == 1209600


def test_6_pairs_fifo_cap_200():
    s = _iw()
    for i in range(201):
        s._m198_emit_data_correction(_node("node:a%d" % i), _node("node:b%d" % i),
                                     "1", "2")
    assert len(s._m198_correction_pairs) == 200
    assert PulseInnerWorld._m198_pair_key("node:a0", "node:b0") not in s._m198_correction_pairs
