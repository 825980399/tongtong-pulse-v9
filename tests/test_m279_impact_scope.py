# -*- coding: utf-8 -*-
"""★493.279：SelfInspector.impact_scope 4 用例。"""
from __future__ import annotations

import os

from nucleus.self_inspector import SelfInspector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = {"definition", "callers", "callees", "tests", "configs", "docs", "ledger", "summary"}


def _ins():
    ins = SelfInspector.__new__(SelfInspector)
    ins._project_root = ROOT
    ins._excluded_dirs = ["__pycache__", ".git", "logs", "data", "models", "backups", "tmp"]
    return ins


def test_method_and_keys():
    ins = _ins()
    assert hasattr(ins, "impact_scope")
    r = ins.impact_scope("_sanitize_internal_content")
    assert set(r.keys()) == KEYS


def test_symbol_tests_and_callers():
    r = _ins().impact_scope("_sanitize_internal_content")
    tests = " ".join(r["tests"])
    assert "test_dialog_sanitize_m160.py" in tests
    assert "test_m268_sanitize.py" in tests
    assert any("pulse_inner_world_emotion_aug.py" in c["file"] for c in r["callers"])


def test_file_definition_and_docs():
    r = _ins().impact_scope("organs/identity/PulsePersonalityKernel.py")
    assert any(d.get("kind") == "class" for d in r["definition"])
    assert len(r["docs"]) >= 1


def test_missing_symbol_empty_no_throw():
    r = _ins().impact_scope("__m279_absent_symbol_zzz__")
    assert set(r.keys()) == KEYS
    assert not r["definition"] and not r["callers"] and not r["tests"]
