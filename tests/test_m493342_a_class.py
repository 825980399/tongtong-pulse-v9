# -*- coding: utf-8 -*-
"""493.342：logger 定义/状态入池/质量守卫/INFO/软伤读端/print/净化器分叉。"""
import json
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def test_j1_module_logger_defined_and_importable():
    import organs.core.PulseMetricsCollector as m
    assert m._module_logger is not None
    s = _src("organs/core/PulseMetricsCollector.py")
    assert "_module_logger = get_module_logger(" in s


def test_j3_s3_queue_and_block_write():
    s = _src("nucleus/knowledge/DataQualityGuard.py")
    assert "suspect_S3.jsonl" in s and "block_write" in s
    p = _src("nucleus/mnemosyne/PulseNodePool.py")
    assert 'if _c342.get("block_write")' in p


def test_j7_soft_injury_read_side():
    s = _src("nucleus/self_inspector.py")
    assert "_m342_read_soft_injuries" in s
    assert "soft_injury_aggregate.json" in s


def test_j8_print_baseline_down():
    d = json.load(open(os.path.join(ROOT, "tools/ci/baselines/print_baseline_20261214.json"),
                       encoding="utf-8"))
    assert d["total"] <= 113
    s = _src("nucleus/evolution/ParamPatchManager.py")
    assert "_module_logger" in s and "print(" not in s


def test_j9_sanitizer_fork_is_intentional():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    o = PulseInnerWorld.__new__(PulseInnerWorld)
    o._M268_MARKERS = ()
    o._M268_SELF_TAILS = ()
    assert o._sanitize_answer("你好。") == "你好。"
    assert o._sanitize_internal_content("你好。") == "你好"
    assert o._sanitize_answer("你好") == o._sanitize_internal_content("你好")
