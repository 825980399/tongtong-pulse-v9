# -*- coding: utf-8 -*-
"""★493.439 A166 P0-B：经验 use_count 自动晋升修复（默认开关关）。

覆盖：开关关旧晋升逐字同基线（写入/读取）；开关开低置信/污染/缺置信不晋升且 use_count 照常累加；
高置信干净经验 use_count>=2 正常晋升；两处晋升点均有开关分支；P0-A M49438 口径复用。
"""
from __future__ import annotations

import ast
import inspect
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.ReasoningExperience import (
    M49438_DIAGNOSTIC_SOURCES,
    M49438_DIAGNOSTIC_TYPES,
)
from organs.brain.PulseInnerWorld import PulseInnerWorld

_Q_WRITE = "技术架构是什么"
_A_WRITE = "技术架构是系统的组合方式。"
_Q_READ = "技术架构了解吗"
_VALUE = "技术架构是什么 → 技术架构是系统的组合方式"


class _Pool:
    def __init__(self):
        self.nodes = []

    def add(self, node):
        self.nodes.append(node)
        return node.node_id

    def query(self, evol_level=None, space_path_prefix=None, limit=100, **kw):
        out = []
        for n in self.nodes:
            if evol_level and n.evol_level != evol_level:
                continue
            if space_path_prefix and not str(n.space_path).startswith(space_path_prefix):
                continue
            out.append(n)
        return out[:limit]


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = _Pool()
    iw._log = lambda *a, **kw: None
    return iw


def _node(iw, *, state="candidate", use=1, conf=None, dtype=None, source=None,
          value=_VALUE, keywords=None):
    n = PulseNode(value=value, keywords=list(keywords or ["技术", "架构"]),
                  evol_level="L1", space_path="/经验/应答", importance="B")
    iw._m269_set_exp_meta(n, state, use, "contemplation")
    if conf is not None:
        n.record_confidence = conf
    if dtype is not None:
        n.derivation_type = dtype
    if source is not None:
        n.source = source
    iw.node_pool.add(n)
    return n


def _meta(iw, node):
    return iw._m269_exp_meta(node)


# ================================================================ T01
def test_t01_switch_default_off_old_promotion_verbatim():
    assert config.ENABLE_M49439_USE_COUNT_PROMOTE_FIX is False
    # 写入路径：无任何质量字段，use 1→2 旧逻辑仍晋升 verified
    iw = _iw()
    n = _node(iw, state="candidate", use=1)
    assert iw._m269_write_experience(_Q_WRITE, _A_WRITE, ["技术", "架构"],
                                     method="contemplation")
    meta = _meta(iw, n)
    assert meta["use_count"] == 2 and meta["verify_state"] == "verified"
    # 读取路径：candidate use=2 无质量字段，命中后 use 2→3 且旧逻辑晋升 verified
    iw2 = _iw()
    n2 = _node(iw2, state="candidate", use=2)
    ans = iw2._m269_lookup_experience(_Q_READ)
    assert ans == "技术架构是系统的组合方式"
    meta2 = _meta(iw2, n2)
    assert meta2["use_count"] == 3 and meta2["verify_state"] == "verified"


# ================================================================ T02
@pytest.mark.parametrize("kw", [
    {"conf": 0.3},
    {"conf": 0.49, "dtype": "inductive", "source": "local"},
    {"conf": 0.9, "dtype": "failure_mode", "source": "local"},
    {"conf": 0.9, "dtype": "inductive", "source": "remediation"},
    {"dtype": "inductive", "source": "local"},  # 缺 record_confidence fail-closed
    {"conf": True, "dtype": "inductive", "source": "local"},  # 非法 bool 置信
])
def test_t02_switch_on_write_low_quality_not_promoted_use_count_increments(
        monkeypatch, kw):
    monkeypatch.setattr(config, "ENABLE_M49439_USE_COUNT_PROMOTE_FIX", True,
                        raising=False)
    iw = _iw()
    n = _node(iw, state="candidate", use=1, **kw)
    assert iw._m269_write_experience(_Q_WRITE, _A_WRITE, ["技术", "架构"],
                                     method="contemplation")
    meta = _meta(iw, n)
    assert meta["use_count"] == 2 and meta["verify_state"] == "candidate"
    # 再复用一次：use_count 仍照常累加，仍保持 candidate（不得误晋升）
    assert iw._m269_write_experience(_Q_WRITE, _A_WRITE, ["技术", "架构"],
                                     method="contemplation")
    meta2 = _meta(iw, n)
    assert meta2["use_count"] == 3 and meta2["verify_state"] == "candidate"


# ================================================================ T03
@pytest.mark.parametrize("kw", [
    {"conf": 0.3},
    {"conf": 0.9, "dtype": "failure_mode", "source": "local"},
    {"conf": 0.9, "dtype": "inductive", "source": "remediation"},
    {"dtype": "inductive", "source": "local"},
])
def test_t03_switch_on_read_low_quality_not_promoted_use_count_increments(
        monkeypatch, kw):
    monkeypatch.setattr(config, "ENABLE_M49439_USE_COUNT_PROMOTE_FIX", True,
                        raising=False)
    iw = _iw()
    n = _node(iw, state="candidate", use=2, **kw)
    ans = iw._m269_lookup_experience(_Q_READ)
    assert ans == "技术架构是系统的组合方式"
    meta = _meta(iw, n)
    assert meta["use_count"] == 3 and meta["verify_state"] == "candidate"
    # 再次命中：use 4 仍保持 candidate
    assert iw._m269_lookup_experience(_Q_READ) == "技术架构是系统的组合方式"
    meta2 = _meta(iw, n)
    assert meta2["use_count"] == 4 and meta2["verify_state"] == "candidate"


# ================================================================ T04
def test_t04_switch_on_high_confidence_clean_promotes_normally(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49439_USE_COUNT_PROMOTE_FIX", True,
                        raising=False)
    # 写入路径：边界 0.5 + 干净类型/来源 → 正常晋升
    iw = _iw()
    n = _node(iw, state="candidate", use=1, conf=0.5,
              dtype="inductive", source="local")
    assert iw._m269_write_experience(_Q_WRITE, _A_WRITE, ["技术", "架构"],
                                     method="contemplation")
    meta = _meta(iw, n)
    assert meta["use_count"] == 2 and meta["verify_state"] == "verified"
    # 写入路径：高置信 + clean → 正常晋升
    iw2 = _iw()
    n2 = _node(iw2, state="candidate", use=1, conf=0.9,
               dtype="unknown", source="quality_feedback")
    assert iw2._m269_write_experience(_Q_WRITE, _A_WRITE, ["技术", "架构"],
                                      method="contemplation")
    meta2 = _meta(iw2, n2)
    assert meta2["use_count"] == 2 and meta2["verify_state"] == "verified"
    # 读取路径：高置信干净 candidate use=2 → 正常晋升
    iw3 = _iw()
    n3 = _node(iw3, state="candidate", use=2, conf=0.8,
               dtype="inductive", source="local")
    assert iw3._m269_lookup_experience(_Q_READ) == "技术架构是系统的组合方式"
    meta3 = _meta(iw3, n3)
    assert meta3["use_count"] == 3 and meta3["verify_state"] == "verified"
    # 已 verified 的旧节点不因低质量降级（本批只止自动晋升，不做清洗/降级）
    iw4 = _iw()
    n4 = _node(iw4, state="verified", use=2, conf=0.3)
    assert iw4._m269_lookup_experience(_Q_READ) == "技术架构是系统的组合方式"
    meta4 = _meta(iw4, n4)
    assert meta4["use_count"] == 3 and meta4["verify_state"] == "verified"


# ================================================================ T05
def test_t05_both_promotion_sites_have_switch_branch_and_reuse_p0a():
    assert M49438_DIAGNOSTIC_TYPES == ("failure_mode",)
    assert M49438_DIAGNOSTIC_SOURCES == ("remediation",)
    _src = inspect.getsource(PulseInnerWorld._m269_write_experience)
    _src_r = inspect.getsource(PulseInnerWorld._m269_lookup_experience)
    for _seg in (_src, _src_r):
        assert "_m49439_promote_fix_on()" in _seg
        assert "_m49439_quality_ok(" in _seg
    # AST：两个晋升点方法内各有 if 调用 _m49439_promote_fix_on（禁止只改一处）
    import io
    _tree = ast.parse(io.open(
        os.path.join(_ROOT, "organs", "brain", "PulseInnerWorld.py"),
        encoding="utf-8", errors="replace").read())
    _found = {}
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.FunctionDef) and _n.name in (
                "_m269_write_experience", "_m269_lookup_experience"):
            _calls = [x for x in ast.walk(_n) if isinstance(x, ast.Call)
                      and isinstance(x.func, ast.Attribute)
                      and x.func.attr == "_m49439_promote_fix_on"]
            _found[_n.name] = len(_calls)
    assert _found == {"_m269_write_experience": 1, "_m269_lookup_experience": 1}
    # 缺置信/非法置信 fail-closed（复用 P0-A _m49438_record_conf 口径）
    iw = _iw()
    for _kw in ({"conf": 0.3}, {"conf": None}, {"conf": "0.9"},
                {"conf": True}, {"conf": 0.5}):
        _n = _node(iw, state="candidate", use=1, **_kw)
        _ok = iw._m49439_quality_ok(_n)
        assert _ok is (_kw.get("conf") == 0.5)
