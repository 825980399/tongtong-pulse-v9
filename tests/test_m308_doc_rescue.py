# -*- coding: utf-8 -*-
"""★493.308 四刀：落盘保全 doc / 幂等回填 / 去重择优 / nofetch 垫后。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def _p(organ, method, doc="", has_doc=True, understood=False, nodoc=False):
    return {"organ": organ, "method": method, "has_doc": has_doc, "doc": doc,
            "understood": understood, "m292_nodoc": nodoc,
            "file_path": f"/x/{organ}.py", "file_mtime": 1.0}


def test_308_pending_extra_state_keeps_doc_and_mark():
    l = _l()
    l._code_understanding_progress = {"pending": [
        _p("A", "a", doc="正文A"),
        _p("B", "b", has_doc=False, nodoc=True),
    ], "understood": 0, "total_methods": 2}
    st = l.get_pending_extra_state()["code_understanding_progress"]["pending"]
    assert st[0]["doc"] == "正文A"
    assert st[1]["m292_nodoc"] is True


def test_308_coverage_backfills_doc_on_idempotent_hit():
    l = _l()
    cands = l._m306_scan_candidates()
    c = next(x for x in cands if x.get("doc"))
    old = {"organ": c["organ"], "method": c["method"], "has_doc": True, "doc": "",
           "understood": False, "file_path": c["file_path"],
           "file_mtime": c["file_mtime"]}
    prog = {"pending": [old], "total_methods": 1}
    r = l._m300_ensure_organ_coverage(prog, {"PulseX": {}})
    assert old["doc"] == c["doc"] and r["doc_backfilled"] >= 1


def test_308_dedup_prefers_doc_over_false_understood():
    l = _l()
    prog = {"pending": [
        _p("A", "a", doc="", understood=True),      # 假理解、无 doc
        _p("A", "a", doc="真正文"),                  # 带 doc
    ]}
    l._m301_dedup_pending(prog)
    assert len(prog["pending"]) == 1
    assert prog["pending"][0]["doc"] == "真正文"


def test_308_sampling_relegates_nofetch_to_last():
    l = _l()
    good = _p("A", "a", doc="正文")
    bad = _p("B", "b", doc="正文")
    bad["m308_nofetch"] = True
    batch, stats = l._m307_sample_batch([bad, good], 1)
    assert batch[0] is good
    assert stats["with_doc_text"] == 1 and stats["nodoc"] == 1
