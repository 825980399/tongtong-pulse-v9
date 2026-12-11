# -*- coding: utf-8 -*-
"""★493.311 刀1：DNA 分母剔除 tools/functions，根文件计入。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


def _p(organ, fp, understood=False):
    return {"organ": organ, "method": "m", "has_doc": True, "doc": "d",
            "understood": understood, "file_path": fp, "file_mtime": 1.0}


def test_dna_excludes_tools_and_functions():
    pending = [
        _p("A", "/x/organs/a.py", True),
        _p("B", "/x/organs/b.py", True),
        _p("C", "/x/organs/c.py", False),
        _p("D", "/x/organs/d.py", False),
        _p("E", "/x/nucleus/e.py", True),
        _p("F", "/x/nucleus/f.py", False),
        _p("G", "/x/tools/g.py", False),
        _p("H", "/x/tools/h.py", False),
        _p("I", "/x/functions/i.py", False),
        _p("main", "/x/main.py", True),
    ]
    st = PulseCodeLearner.__new__(PulseCodeLearner)._m310_mastery_stats(
        {"pending": pending}, {"A", "B", "C", "D"})
    assert st["all"] == [10, 4]
    assert st["dna"] == [7, 4]        # 4 器官 + 2 机制 + 1 根文件
