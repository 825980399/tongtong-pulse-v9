# -*- coding: utf-8 -*-
"""★493.257：L2 merge 追加阈值 800→300；值到 300 冻结，账照走。"""
from organs.body.PulseLiver import PulseLiver
from nucleus.mnemosyne.PulseNode import PulseNode

NEW = "新" * 60


class _Kal:
    def __init__(self, existing):
        self.existing = existing

    def query_nodes(self, **kwargs):
        return [self.existing]


def _liver(existing):
    p = PulseLiver.__new__(PulseLiver)
    p.node_pool = object()
    p._kal = _Kal(existing)
    p._log = lambda *a, **k: None
    p.info_field = None
    p.pulse_core = None
    p.organ_name = "肝"
    p.snapshot = None
    p._last_snapshot_save_time = 0.0
    p._last_optimize_time = 0.0
    p._m209_note_deleted = lambda nid: None
    return p


def _existing(value):
    return PulseNode(value=value, keywords=["a", "b", "c", "d"],
                     source_organ="肝", evol_level=PulseNode.EVOL_L2,
                     importance=PulseNode.IMPORTANCE_A)


def _merge(existing):
    p = _liver(existing)
    nodes = [PulseNode(value="src", source_organ="肝") for _ in range(3)]
    return p._try_merge_duplicate_l2(
        "/p", nodes, ["a", "b", "c", "e"], [NEW], "p")


def test_under_300_appends():
    ex = _existing("a" * 280)
    before = ex.trust_score
    assert _merge(ex) is True
    assert len(ex.value) > 280
    assert ex.value.endswith(NEW)
    assert ex.trust_score == before + 3.0
    assert ex.source_count == 3


def test_350_no_append_but_ledger_updates():
    ex = _existing("a" * 350)
    before = ex.trust_score
    assert _merge(ex) is True
    assert ex.value == "a" * 350
    assert ex.trust_score == before + 3.0
    assert ex.source_count == 3
    assert "e" in ex.keywords


def test_boundary_299_300_side():
    for n, should_append in ((305, False), (302, False), (299, True)):
        ex = _existing("a" * n)
        _merge(ex)
        assert (len(ex.value) > n) is should_append


def test_duplicate_sample_no_append():
    ex = _existing(NEW[:30] + "x" * 320)
    before = ex.value
    _merge(ex)
    assert ex.value == before
