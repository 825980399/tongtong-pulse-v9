# -*- coding: utf-8 -*-
"""★493.312 零结论门禁：拦得住 / 不乱拦 / 逃生留痕。"""
from __future__ import annotations

import os

import tools.ci.zero_claim_gate as g

_TASK = "docs/路灯与星轨对话/任务书/x.md"
_REPORT = "docs/分析报告/x.md"


def _one(text, marker=None):
    lines = [text] if marker is None else [text, marker]
    return g.evaluate(_TASK, lines, [1])


def test_1_no_marker_fails():
    assert len(_one("全库 0 import")) == 1


def test_2_valid_marker_passes():
    assert _one("全库 0 import",
                "<!-- zero-claim: cmd=zero_claim.py dirs=organs,nucleus hit=0 positive=5 -->") == []


def test_3_positive_zero_fails():
    assert len(_one("全库 0 import",
                    "<!-- zero-claim: cmd=x dirs=organs,nucleus hit=0 positive=0 -->")) == 1


def test_4_single_dir_fails():
    assert len(_one("全库 0 import",
                    "<!-- zero-claim: cmd=x dirs=organs hit=0 positive=5 -->")) == 1


def test_5_missing_hit_fails():
    assert len(_one("全库 0 import",
                    "<!-- zero-claim: cmd=x dirs=organs,nucleus positive=5 -->")) == 1


def test_6_report_not_gated():
    assert g.evaluate(_REPORT, ["全库 0 import"], [1]) == []


def test_7_escape_env_skips_and_logs(monkeypatch, tmp_path):
    monkeypatch.setenv("ZERO_CLAIM_GATE", "0")
    monkeypatch.setattr(g, "_root", lambda: str(tmp_path))
    assert g.main() == 0
    _p = os.path.join(str(tmp_path), "logs", "zero_claim_gate_skip.log")
    assert os.path.isfile(_p) and os.path.getsize(_p) > 0
