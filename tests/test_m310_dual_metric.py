# -*- coding: utf-8 -*-
"""★493.310 刀1：双指标 + 五层掌握率（逐条统计，不信计数器）。"""
from __future__ import annotations

from organs.brain.PulseCodeLearner import PulseCodeLearner


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = None
    return l


def _p(organ, fp, understood):
    return {"organ": organ, "method": "m", "has_doc": True, "doc": "d",
            "understood": understood, "file_path": fp, "file_mtime": 1.0}


def _prog():
    return {"understood": 999, "total_methods": 7, "pending": [
        _p("PulseLiver", "/x/organs/body/PulseLiver.py", True),
        _p("PulseLiver", "/x/organs/body/PulseLiver.py", False),
        _p("pulse_inner_world_a", "/x/organs/brain/pulse_inner_world_a.py", True),
        _p("PatchManager", "/x/nucleus/PatchManager.py", True),
        _p("PatchManager", "/x/nucleus/PatchManager.py", False),
        _p("x", "/x/tools/a.py", False),
        _p("main", "/x/main.py", False),
    ]}


def test_310_dual_and_layers():
    l = _l()
    st = l._m310_mastery_stats(_prog(), {"PulseLiver", "PulseOther"})
    assert st["all"] == [7, 3]
    assert st["body"] == [3, 2]          # 2 个 PulseLiver + 1 个 mixin
    assert st["layers"]["organ"] == [3, 2]
    assert st["layers"]["nucleus"] == [2, 1]
    assert st["layers"]["tools"] == [1, 0]
    assert st["layers"]["functions"] == [0, 0]
    assert st["layers"]["other"] == [1, 0]


def test_310_log_lines_format():
    l = _l()
    lines = []
    l._log = lambda lv, msg, **k: lines.append(str(msg))
    l._m310_log_mastery(_prog(), {"PulseLiver"})
    assert lines[0].startswith("[310] 掌握率 身体=")
    assert "DNA=" in lines[0] and "(" in lines[0] and ")" in lines[0]
    assert lines[1].startswith("[310] 分层 器官=")
    assert "工具=" in lines[1] and "底层=" in lines[1] and "其他=" in lines[1]
    assert lines[2].startswith("[310] 计数 逐条=3 计数器=999")


def test_310_ignores_counter():
    l = _l()
    st = l._m310_mastery_stats({"understood": 10000, "pending": [
        _p("A", "/x/nucleus/A.py", False)]}, set())
    assert st["all"] == [1, 0]
