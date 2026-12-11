# -*- coding: utf-8 -*-
"""★493.309 刀1：软伤总闸开闸（验末端产物，不验开关值）。"""
from __future__ import annotations

import json
import os

import config
import nucleus._silent_except as se
import nucleus.soft_injury as si


def _patch_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(si, "_ROWS", str(tmp_path / "soft_injuries.jsonl"))
    monkeypatch.setattr(si, "_STATE", str(tmp_path / "soft_injury_state.json"))
    monkeypatch.setattr(config, "ENABLE_M49388_SOFT_INJURY", True, raising=False)


def _rows():
    if not os.path.isfile(si._ROWS):
        return []
    with open(si._ROWS, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def test_309_silent_exc_warning_reaches_queue(monkeypatch, tmp_path):
    _patch_paths(monkeypatch, tmp_path)
    se._M49390_SOFT_LAST.clear()
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True, raising=False)
    se.silent_exc(RuntimeError("m309 probe"), where="309test", level="warning")
    rs = _rows()
    assert rs and rs[-1]["source"] == "silent_exc"


def test_309_rows_path_is_absolute():
    assert os.path.isabs(si._ROWS) and os.path.isabs(si._STATE)


def test_309_retain_keeps_newest(monkeypatch, tmp_path):
    _patch_paths(monkeypatch, tmp_path)
    for i in range(501):
        si.note_soft("test", "soft_observe", _evidence=f"row-{i}")
    with open(si._ROWS, encoding="utf-8") as f:
        lines = [x for x in f if x.strip()]
    assert len(lines) <= 500
    assert "row-500" in lines[-1]


def test_309_same_where_throttled_60s(monkeypatch, tmp_path):
    _patch_paths(monkeypatch, tmp_path)
    se._M49390_SOFT_LAST.clear()
    monkeypatch.setattr(config, "ENABLE_M49390_SOFT_REPORT_WIRING", True, raising=False)
    se.silent_exc(RuntimeError("x1"), where="309same", level="warning")
    n1 = len(_rows())
    se.silent_exc(RuntimeError("x2"), where="309same", level="warning")
    n2 = len(_rows())
    assert n1 == 1 and n2 == 1
