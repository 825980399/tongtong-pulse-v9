# -*- coding: utf-8 -*-
"""★493.214：tracemalloc framenum 防呆分档（纯函数）+ 接线断言。"""
import os

import config
from main import _m214_framenum_verdict


def test_1_framenum_30_forbidden():
    ok, lvl, why = _m214_framenum_verdict(30)
    assert (ok, lvl, why) == (False, "error", "framenum_ge_20_forbidden")


def test_2_framenum_20_boundary_forbidden():
    ok, lvl, _ = _m214_framenum_verdict(20)
    assert ok is False and lvl == "error"


def test_3_framenum_10_warning():
    ok, lvl, why = _m214_framenum_verdict(10)
    assert ok is True and lvl == "warning" and why == "framenum_unevaluated_6_19"


def test_4_framenum_3_info():
    ok, lvl, why = _m214_framenum_verdict(3)
    assert ok is True and lvl == "info" and why == "framenum_low_frame_le_5"


def test_5_framenum_0_normalized():
    ok, lvl, why = _m214_framenum_verdict(0)
    assert ok is True and lvl == "info" and why == "framenum_normalized_to_1"


def test_6_main_wired_and_config_values_untouched():
    src = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "main.py"),
               encoding="utf-8").read()
    assert "_m214_framenum_verdict(_m493102_framenum)" in src
    assert config.ENABLE_M493102_TRACEMALLOC_RESIDENT is False
    assert config.M493_TRACEMALLOC_FRAMENUM == 30
