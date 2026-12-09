# -*- coding: utf-8 -*-
"""★493.284：D1 gate / D3 method_at_line / D4 放弃五要素。"""
from __future__ import annotations

import os

from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor
from nucleus.self_inspector import SelfInspector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _executor():
    ex = SafeEvolutionExecutor.__new__(SafeEvolutionExecutor)
    ex._project_root = ROOT
    ins = SelfInspector.__new__(SelfInspector)
    ins._project_root = ROOT
    ins._excluded_dirs = ["__pycache__", ".git", "logs", "data", "models", "backups", "tmp"]
    ex._self_inspector = ins
    return ex


def test_method_at_line():
    ins = _executor()._self_inspector
    assert ins.method_at_line("organs/body/PulseLiver.py", 294) == "_on_digest_knowledge"
    assert ins.method_at_line("no/such.py", 1) == ""
    assert ins.method_at_line("organs/body/PulseLiver.py", 0) == ""
    assert ins.method_at_line("organs/body/PulseLiver.py", 999999) == ""


def test_d1_gate_and_d3_enrich():
    ex = _executor()
    issues = []
    for i in range(5):
        issues.append({"type": "business_empty_aggregate",
                       "file": "organs/body/PulseLiver.py", "line": 294})
    for i in range(2):
        issues.append({"type": "ruff", "file": "organs/body/PulseLiver.py", "line": 294})
    kept, non, groups = ex._m284_gate_issues(issues, ex._self_inspector)
    assert non == 5 and len(kept) == 2
    assert all(k.get("method") == "_on_digest_knowledge" for k in kept)


def test_d4_three_layers_five_elements():
    ex = _executor()
    ex._m284_skip_stats = {"by_layer": {}, "by_type": {}}
    layers = ["定位层", "执行层", "判据层"]
    for layer in layers:
        rec = ex._m284_skip_report(
            {"type": "business_empty_aggregate", "file": "x.py", "line": 1},
            layer, known="文件已定位", unknown="缺方法名", why="上游无 AST 反查",
            next_step="D3 覆盖（路灯）")
        assert set(rec) >= {"known", "unknown", "why", "blocked_at", "next"}
        assert rec["blocked_at"] == layer
    assert ex._m284_skip_stats["by_layer"]["定位层"] == 1
    ex._m284_skip_dump()
    assert ex._m284_skip_stats["by_layer"] == {}
