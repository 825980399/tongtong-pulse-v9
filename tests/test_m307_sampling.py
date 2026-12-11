# -*- coding: utf-8 -*-
"""★493.307 刀1：可学优先取样（有 doc 前置，元素同一性，不改原队列）。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def _p(i, has_doc, doc=""):
    return {"organ": f"O{i}", "method": f"m{i}", "has_doc": has_doc, "doc": doc,
            "understood": False, "file_path": f"/x/{i}.py", "file_mtime": 1.0}


def test_307_doc_entries_come_first():
    l = _l()
    pending = [_p(0, False), _p(1, False), _p(2, True), _p(3, True, "正文")]
    batch, stat = l._m307_sample_batch(pending, 2)
    assert [p["method"] for p in batch] == ["m3", "m2"]
    assert stat["hasdoc"] == 2 and stat["with_doc_text"] == 1 and stat["nodoc"] == 2


def test_307_batch_keeps_same_dict_identity():
    l = _l()
    pending = [_p(0, False), _p(1, True), _p(2, True)]
    batch, _ = l._m307_sample_batch(pending, 3)
    assert all(any(b is p for p in pending) for b in batch)


def test_307_pending_order_unchanged():
    l = _l()
    pending = [_p(0, False), _p(1, True), _p(2, False)]
    before = [id(p) for p in pending]
    l._m307_sample_batch(pending, 2)
    assert [id(p) for p in pending] == before


def test_307_all_doc_batch_when_enough():
    l = _l()
    pending = [_p(i, False) for i in range(5)] + [_p(10 + i, True) for i in range(20)]
    batch, stats = l._m307_sample_batch(pending, 20)
    assert stats["hasdoc"] == 20
    assert all(p["has_doc"] for p in batch)
