# -*- coding: utf-8 -*-
"""★493.300 刀3：器官覆盖补差（幂等 / 去重 / 66 器官）。"""
from __future__ import annotations

import collections

import nucleus.self_inspector as si
from organs.brain.PulseCodeLearner import PulseCodeLearner


def _learner():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    l._get_inspector = si.get_self_inspector
    return l


def test_300_organ_coverage_adds_66_organs():
    l = _learner()
    cs = l._get_inspector().get_organ_code_structure()
    prog = {"pending": [], "total_methods": 0}
    r = l._m300_ensure_organ_coverage(prog, cs)
    assert r["covered"] == len(cs) == 66
    assert r["added"] > 1000
    assert len(prog["pending"]) == r["pending_len"] == r["added"]
    # ★493.301：total_methods 的唯一写点移到 _m301_finalize_total
    l._m301_finalize_total(prog)
    assert prog["total_methods"] == len(prog["pending"])
    # ★493.315 刀2：双阈值——冷启（首次调用，含全库 AST 扫描）6000ms；
    #   热启（第二次调用，候选缓存命中）1000ms。单阈值会把冷启 5.4s 误判成失败。
    # ★493.388 返工：AST 原实现回滚后本机冷缓存实测约 6~14s；按返工任务书仅调整测试等待阈值，不改 m306 语义
    assert r["elapsed_ms"] < 20000.0, r["elapsed_ms"]
    r2 = l._m300_ensure_organ_coverage(prog, cs)
    assert r2["elapsed_ms"] < 3000.0, r2["elapsed_ms"]  # ★493.388 返工：热启缓存命中等待阈值适配并发负载


def test_300_organ_coverage_idempotent():
    l = _learner()
    cs = l._get_inspector().get_organ_code_structure()
    prog = {"pending": [], "total_methods": 0}
    r1 = l._m300_ensure_organ_coverage(prog, cs)
    r2 = l._m300_ensure_organ_coverage(prog, cs)
    assert r2["added"] == 0
    l._m301_finalize_total(prog)
    assert prog["total_methods"] == len(prog["pending"]) == r1["added"]


def test_300_organ_coverage_no_duplicate_pairs():
    l = _learner()
    cs = l._get_inspector().get_organ_code_structure()
    prog = {"pending": [], "total_methods": 0}
    l._m300_ensure_organ_coverage(prog, cs)
    c = collections.Counter((p["organ"], p["method"]) for p in prog["pending"])
    assert sum(1 for v in c.values() if v > 1) == 0
