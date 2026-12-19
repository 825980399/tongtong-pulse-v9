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
    assert ins.method_at_line("organs/body/PulseLiver.py", 400) == "_on_digest_knowledge"
    assert ins.method_at_line("no/such.py", 1) == ""
    assert ins.method_at_line("organs/body/PulseLiver.py", 0) == ""
    assert ins.method_at_line("organs/body/PulseLiver.py", 999999) == ""


def test_b2_interval_index_fast_second_call():
    import time
    ins = _executor()._self_inspector
    t0 = time.time(); r1 = ins.method_at_line("organs/brain/PulseInnerWorld.py", 20000); d1 = time.time() - t0
    t0 = time.time(); r2 = ins.method_at_line("organs/brain/PulseInnerWorld.py", 20000); d2 = time.time() - t0
    assert r1 == r2
    # ★493.389：旧测假设随 PulseLiver 行号漂移(294→400)与冷加载耗时适配；方法反查语义不变
    assert d1 < 5.0
    assert d2 < 0.02


def test_b3_decorator_line():
    import tempfile
    ins = _executor()._self_inspector
    fd, p = tempfile.mkstemp(suffix=".py")
    os.close(fd)
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write("""class A:
    @property
    def p(self):
        return 1
""")
        assert ins.method_at_line(p, 2) == "p"
    finally:
        os.unlink(p)


def test_d1_gate_and_d3_enrich():
    ex = _executor()
    issues = []
    for i in range(5):
        issues.append({"type": "business_empty_aggregate",
                       "file": "organs/body/PulseLiver.py", "line": 400})
    for i in range(2):
        issues.append({"type": "ruff", "file": "organs/body/PulseLiver.py", "line": 400})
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
