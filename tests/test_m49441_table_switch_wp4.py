# -*- coding: utf-8 -*-
"""★493.441 A164 WP-4：统一表切换（ENABLE_M49432_TABLE_SWITCH 默认关）。

覆盖：关时逐字旧 _M49391_INTENT_MAP；开时 Cortex 读 intent_capability_table.lookup，
26/26 route_key_8 对账一致、primary_action/capability_ids/status 来自表；G6 不再依赖旧 map；
非 available/未映射 → unsupported 不回落知识；旧 map 仅 lookup 未命中兜底；G5 异常保持。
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
from nucleus import action_dispatcher as AD
from nucleus import intent_capability_table as ICT
from nucleus.qica.IntentChannels import ALL_INTENTS
from organs.brain.PulseCortex import PulseCortex

_ROUTES8 = frozenset(("身份", "关系", "知识", "代码", "状态", "创作", "规划", "分析"))


def _c():
    return PulseCortex.__new__(PulseCortex)


# ================================================================ T01
def test_t01_switch_off_old_map_verbatim_and_table_not_read(monkeypatch):
    assert config.ENABLE_M49432_TABLE_SWITCH is False
    c = _c()
    # 关时不得读取统一表（lookup 被 poison，调用即失败）
    monkeypatch.setattr(ICT, "lookup",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("table_lookup_must_not_run")))
    monkeypatch.setattr(config, "ENABLE_M49432_TABLE_SWITCH", False, raising=False)
    for _it in ALL_INTENTS:
        _d = c._map_qica_result_to_intent_detail(_it, "fast")
        assert set(_d.keys()) == {"semantic_mapping_version", "qica_intent_raw",
                                  "qica_intent_mapped", "mapping_fallback"}
        assert _d["semantic_mapping_version"] == "v1_20261219"
        assert _d["qica_intent_raw"] == _it
        assert _d["qica_intent_mapped"] == PulseCortex._M49391_INTENT_MAP[_it]
        assert _d["qica_intent_mapped"] in _ROUTES8
        assert _d["mapping_fallback"] is False
        assert c._map_qica_result_to_intent(_it, "fast") == _d["qica_intent_mapped"]
    # 未知/NULL 旧兜底知识（零回归）
    _u = c._map_qica_result_to_intent_detail("未知新意图_XYZ", "fast")
    assert _u["qica_intent_mapped"] == "知识" and _u["mapping_fallback"] is True
    assert c._map_qica_result_to_intent(None, "fast") == "知识"


# ================================================================ T02
def test_t02_switch_on_26_route_reconcile_with_table(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_TABLE_SWITCH", True, raising=False)
    c = _c()
    _mismatch = []
    _n_avail = 0
    _n_unsup = 0
    for _it in ALL_INTENTS:
        _row = ICT.lookup(_it)
        _d = c._map_qica_result_to_intent_detail(_it, "fast")
        if _d["route_key_8"] != PulseCortex._M49391_INTENT_MAP.get(_it) \
                or _d["route_key_8"] != _row["route_key_8"]:
            _mismatch.append((_it, _d["route_key_8"],
                              PulseCortex._M49391_INTENT_MAP.get(_it),
                              _row["route_key_8"]))
        assert _d["primary_action"] == _row["primary_action"], (_it, _d, _row)
        assert _d["capability_ids"] == _row["capability_ids"], (_it, _d, _row)
        assert _d["status"] == _row["status"], (_it, _d, _row)
        assert _d["semantic_mapping_version"] == "v1_20261219"
        assert _d["qica_intent_raw"] == _it
        if _row["status"] == "available":
            _n_avail += 1
            assert _d["qica_intent_mapped"] == _row["route_key_8"]
            assert _d["qica_intent_mapped"] in _ROUTES8
            assert _d["mapping_fallback"] is False
        else:
            _n_unsup += 1
            assert _d["qica_intent_mapped"] == "unsupported"
            assert _d["qica_intent_mapped"] != "知识"
            assert _d["mapping_fallback"] is False
        assert c._map_qica_result_to_intent(_it, "fast") == _d["qica_intent_mapped"]
    assert _mismatch == [], _mismatch
    assert len(ALL_INTENTS) == 26
    assert _n_avail == 13 and _n_unsup == 13


# ================================================================ T03
def test_t03_g6_cortex_reads_lookup_old_map_only_fallback(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_TABLE_SWITCH", True, raising=False)
    _src = inspect.getsource(PulseCortex._map_qica_result_to_intent_detail)
    assert "intent_capability_table" in _src and "lookup(" in _src
    assert _src.find("lookup(_raw)") != -1
    assert _src.find("lookup(_raw)") < _src.find("_M49391_INTENT_MAP.get(_raw)")
    _tree = ast.parse(inspect.getsource(PulseCortex))
    _found = False
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.FunctionDef) \
                and _n.name == "_map_qica_result_to_intent_detail":
            for _x in ast.walk(_n):
                if isinstance(_x, ast.Call) and isinstance(_x.func, ast.Attribute) \
                        and _x.func.attr == "lookup":
                    _found = True
    assert _found is True
    # 旧 map 清空后：开表仍按统一表映射（证明不是主路径）
    monkeypatch.setattr(PulseCortex, "_M49391_INTENT_MAP", {})
    c = _c()
    for _it in ALL_INTENTS:
        _row = ICT.lookup(_it)
        _d = c._map_qica_result_to_intent_detail(_it, "fast")
        if _row["status"] == "available":
            assert _d["qica_intent_mapped"] == _row["route_key_8"]
        else:
            assert _d["qica_intent_mapped"] == "unsupported"
    # 行为级：Cortex 实际调用 ICT.lookup（改表结果即改映射）
    monkeypatch.setattr(PulseCortex, "_M49391_INTENT_MAP",
                        dict(PulseCortex._M49391_INTENT_MAP))
    _orig_lookup = ICT.lookup
    monkeypatch.setattr(ICT, "lookup", lambda it: (
        {"intent": it, "route_key_8": "创作", "primary_action": "respond_chat",
         "capability_ids": ["dialogue_state_query"], "status": "available"}
        if it == "知识查询" else _orig_lookup(it)))
    _d2 = _c()._map_qica_result_to_intent_detail("知识查询", "fast")
    assert _d2["route_key_8"] == "创作" and _d2["qica_intent_mapped"] == "创作"


# ================================================================ T04
def test_t04_g5_method_mismatch_still_recorded(monkeypatch):
    assert AD.intent_method_mismatch("knowledge_retrieve", "direct_answer") is True
    assert AD.intent_method_mismatch("knowledge_retrieve", "knowledge_retrieve") is False
    _res = {"frame_id": "sf_441_g5", "plan_id": "cp_sf_441_g5", "status": "ok",
            "provider": "p:q", "evidence": [{"id": "e1", "source": "s",
                                             "summary": "x", "unverified": False}],
            "gap": "", "external_unverified": False, "elapsed_ms": 0.0,
            "schema_version": AD.SCHEMA_VERSION, "goal_id": "g1",
            "capability_id": "local_knowledge_retrieve"}
    monkeypatch.setattr(config, "ENABLE_M49432_TABLE_SWITCH", True, raising=False)
    _f = AD.reconcile_trace_fields({"frame_id": "sf_441_g5"}, _res,
                                   suggested_method="knowledge_retrieve",
                                   actual_method="direct_answer")
    assert _f.get("action_anomaly") == "intent_method_mismatch"
    assert "would_handler" not in _f and "handled_by" not in _f
    _f2 = AD.reconcile_trace_fields({"frame_id": "sf_441_g5"}, _res,
                                    suggested_method="knowledge_retrieve",
                                    actual_method="knowledge_retrieve")
    assert "action_anomaly" not in _f2


# ================================================================ T05
def test_t05_unsupported_not_silent_knowledge_fallback_and_legacy_fallback(
        monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49432_TABLE_SWITCH", True, raising=False)
    c = _c()
    # 外部搜索/子代理/学习成长等非 available 意图：明确 unsupported，不得回落知识
    for _it, _pa, _rk in (("搜索获取", "external_search", "知识"),
                          ("子代理任务", "none", "规划"),
                          ("学习成长", "legs_learn_log", "状态"),
                          ("规则查阅", "local_knowledge_retrieve", "知识")):
        _d = c._map_qica_result_to_intent_detail(_it, "fast")
        assert _d["qica_intent_mapped"] == "unsupported"
        assert _d["qica_intent_mapped"] != "知识"
        assert _d["primary_action"] == _pa
        assert _d["route_key_8"] == _rk
        assert _d["status"] == "unsupported"
    for _it in ALL_INTENTS:
        if ICT.lookup(_it)["status"] != "available":
            _d = c._map_qica_result_to_intent_detail(_it, "fast")
            assert _d["qica_intent_mapped"] == "unsupported", (_it, _d)
    # 未映射（统一表与旧 map 均未命中）→ unsupported（不静默知识兜底）
    for _raw in ("未知新意图_XYZ", None, ""):
        _d = c._map_qica_result_to_intent_detail(_raw, "fast")
        assert _d["qica_intent_mapped"] == "unsupported"
        assert _d["qica_intent_mapped"] != "知识"
        assert _d["route_key_8"] == "" and _d["primary_action"] == "none"
        assert _d["status"] == "unsupported"
        assert _d["mapping_fallback"] is True
    # 旧 map 仅作 lookup 未命中兜底
    monkeypatch.setattr(PulseCortex, "_M49391_INTENT_MAP",
                        dict(PulseCortex._M49391_INTENT_MAP, **{"旧专有意图": "知识"}))
    _dl = c._map_qica_result_to_intent_detail("旧专有意图", "fast")
    assert _dl["qica_intent_mapped"] == "知识"
    assert _dl["route_key_8"] == "知识"
    assert _dl["status"] == "legacy_fallback"
    assert _dl["mapping_fallback"] is True
