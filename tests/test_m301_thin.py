# -*- coding: utf-8 -*-
"""★493.301 刀3：无 doc 条目只打标记（不删条目），已理解不受影响。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def _p(organ, method, has_doc=True, understood=False, nodoc=False):
    return {"organ": organ, "method": method, "has_doc": has_doc,
            "understood": understood, "m292_nodoc": nodoc}


def test_301_thin_marks_nodoc_without_deleting():
    l = _l()
    prog = {"pending": [_p("A", "a", has_doc=False), _p("B", "b", has_doc=True)]}
    assert l._m301_thin_nodoc_queue(prog) == 1
    assert len(prog["pending"]) == 2, "瘦身不许删条目（分母是 len(pending)）"
    assert prog["pending"][0]["m292_nodoc"] is True


def test_301_thin_skips_understood_and_nodoc_already():
    l = _l()
    prog = {"pending": [
        _p("A", "a", has_doc=False, understood=True),
        _p("B", "b", has_doc=False, nodoc=True),
    ]}
    assert l._m301_thin_nodoc_queue(prog) == 0
    assert not prog["pending"][0].get("m292_nodoc")
    assert prog["pending"][1]["m292_nodoc"] is True


def test_301_thin_idempotent():
    l = _l()
    prog = {"pending": [_p("A", "a", has_doc=False)]}
    assert l._m301_thin_nodoc_queue(prog) == 1
    assert l._m301_thin_nodoc_queue(prog) == 0


def test_301_rescue_code_path_exists():
    """救回机制在 mtime 变化时 pop 标记（真实 _learn 路径证据见证据件）。"""
    with open("organs/brain/PulseCodeLearner.py", encoding="utf-8") as f:
        s = f.read()
    assert '_p.pop("m292_nodoc", None)' in s
