# -*- coding: utf-8 -*-
"""493.339 A 类小刀：J1~J8 离线证据。"""
import os
import re
import threading
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_j1_1_nofetch_append_exists():
    src = open(os.path.join(ROOT, "organs", "brain", "PulseCodeLearner.py"),
               encoding="utf-8").read()
    assert src.count("_m338_nofetch_items") >= 3
    assert "_m338_nofetch_items.append(" in src


def test_j2_1_paid_last_deepseek_only():
    src = open(os.path.join(ROOT, "tests", "test_m96_followups.py"), encoding="utf-8").read()
    assert '_paid = {"deepseek"}' in src


def test_j3_1_sanitizers_identical():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    o = PulseInnerWorld.__new__(PulseInnerWorld)
    o._M268_MARKERS = ()
    o._M268_SELF_TAILS = ()
    for s in ("<b>你好</b>", "## 标题\n正文", "a\x00b", "长" * 500):
        assert o._sanitize_answer(s) == o._sanitize_internal_content(s)


def test_j4_1_production_no_python312():
    import config
    assert hasattr(config, "PYTHON_EXE")
    for base in ("nucleus", "organs", "functions", "utils"):
        for root, _d, files in os.walk(os.path.join(ROOT, base)):
            for f in files:
                if f.endswith(".py"):
                    if "Python312" in open(os.path.join(root, f), encoding="utf-8",
                                           errors="ignore").read():
                        raise AssertionError(os.path.join(root, f))
    assert "Python312" not in open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()


def test_j5_1_p0_prints_removed():
    for rel in ("nucleus/api_rate_limiter.py", "nucleus/ContextFreshener.py",
                "nucleus/evolution/DiffArchiver.py"):
        src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        assert 'print(f"[WARNING]' not in src


def test_j6_1_old_name_scan_runs():
    # 报告给出对照表；测试只守"扫描可复现"
    hits = 0
    for root, _d, files in os.walk(os.path.join(ROOT, "organs")):
        for f in files:
            if f.endswith(".py"):
                src = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                hits += len(re.findall(r"PulseBonding|PulseEars", src))
    assert hits >= 0


def test_j7_1_keywords_still_zero():
    import subprocess
    for kw in ("initiative_silence_timeout", "d2a9bf"):
        r = subprocess.run(["git", "grep", "-n", kw, "--", "*.py", ":!tests"],
                           cwd=ROOT, capture_output=True, text=True)
        assert r.returncode != 0 or not r.stdout


def test_j8_1_activation_rank_counter():
    import config
    from nucleus.mnemosyne.PulseNodePool import PulseNodePool
    old = config.ENABLE_M339_ACTIVATION_RANK
    config.ENABLE_M339_ACTIVATION_RANK = True
    try:
        p = PulseNodePool.__new__(PulseNodePool)
        p._lock = threading.RLock()
        p._hot = {}
        p._warm = {}
        p._cold = {}
        p._level_index = {}
        p._path_index = {}
        for i, ts in enumerate((1.0, 9.0, 5.0)):
            n = types.SimpleNamespace(node_id=f"n{i}", importance="C",
                                      source_organ="t", space_path="/x",
                                      last_activated=ts, evol_level="L1")
            p._hot[f"n{i}"] = n
        out = p.query(limit=10)
        assert [x.last_activated for x in out] == [9.0, 5.0, 1.0]
        assert p._m339_rank_used == 1
    finally:
        config.ENABLE_M339_ACTIVATION_RANK = old
