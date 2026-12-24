# -*- coding: utf-8 -*-
"""★493.434 A164 WP-0：SemanticFrame v2.1 契约 + 26 意图能力表 + provider 稳定别名。

纯契约测试：不接路由/执行/网络；旧 v2 schema 与旧测试口径不变。
"""
from __future__ import annotations

import os
import re
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import capability_plan as CP
from nucleus import intent_capability_table as ICT
from nucleus import semantic_frame_v2 as SF
from nucleus.qica.IntentChannels import ALL_INTENTS


def _cls(**over):
    d = {"intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
         "knowledge_paths": ["/知识"], "confidence": 0.8,
         "semantic_mapping_version": "v1_20261219"}
    d.update(over)
    return d


def _v21(**over):
    kw = {
        "raw_text": "帮我搜索郑州今天的天气",
        "cid": "cid-wp0-434",
        "classification": _cls(intent_type="搜索获取"),
        "now": 1790000000.0,
        "goal_action": "external_search",
        "slots": {"time": "今天", "place": "郑州", "object": "", "topic": "天气", "action": "搜索"},
        "intent": {"qica_raw": "搜索获取", "mapped": "知识", "route_key_8": "知识",
                   "source": "local"},
        "executor": {"capability_id": "external_search",
                     "provider": "action_dispatch:external_search",
                     "mode": "search", "read_only": False},
        "confidences": {"intent_confidence": 0.9, "evidence_confidence": 0.0,
                        "execution_confidence": 0.6},
        "uncertainties": ["evidence_insufficient"],
    }
    kw.update(over)
    return SF.build_semantic_frame(**kw)


def test_t01_config_switch_default_false_and_v2_old_schema_unchanged():
    assert config.ENABLE_M49432_FRAME_V21 is False
    assert SF.SCHEMA_VERSION == "semantic_frame_v2"
    assert SF.SCHEMA_VERSION_V21 == "semantic_frame_v2_1"
    # 旧 v2 builder 缺省不写 v2.1 字段且仍按旧规则通过
    f = SF.build_semantic_frame(raw_text="分析你的推理逻辑哪里存在缺陷", cid="c-v2",
                                classification=_cls(), now=1.0)
    assert f and f["schema_version"] == SF.SCHEMA_VERSION
    assert not any(k in f for k in SF.V21_FIELDS)
    assert SF.validate_semantic_frame(f) == (True, "")
    # v2 帧塞入 v2.1 字段必须被 additionalProperties 拒绝（禁止静默放行）
    for k in SF.V21_FIELDS:
        bad = dict(f)
        bad[k] = _v21()[k]
        ok, why = SF.validate_semantic_frame(bad)
        assert ok is False and why == "additionalProperties", (k, why)


def test_t02_v21_valid_and_build_defaults_pure():
    f = _v21()
    ok, why = SF.validate_semantic_frame(f)
    assert ok is True and why == "", why
    assert f["schema_version"] == SF.SCHEMA_VERSION_V21
    assert f["goal_action"] == "external_search"
    assert f["slots"] == {"time": "今天", "place": "郑州", "object": "", "topic": "天气",
                          "action": "搜索"}
    assert set(f["slots"]) == set(SF.SLOT_KEYS)
    assert f["intent"]["route_key_8"] == "知识" and f["intent"]["source"] == "local"
    assert f["executor"]["capability_id"] == "external_search"
    assert f["confidences"]["intent_confidence"] == 0.9
    # frame_id 稳定（同 cid/raw/now 两次相同）
    f2 = _v21()
    assert f["frame_id"] == f2["frame_id"] and re.match(r"^sf_[0-9a-f]{12}$", f["frame_id"])
    # 只传 schema_version 也可构建合法 v2.1 默认帧（纯函数）
    fd = SF.build_semantic_frame(raw_text="你好", cid="c-def", classification=_cls(), now=2.0,
                                 schema_version=SF.SCHEMA_VERSION_V21)
    assert fd and fd["schema_version"] == SF.SCHEMA_VERSION_V21
    assert fd["goal_action"] == "none" and fd["slots"] == {k: "" for k in SF.SLOT_KEYS}
    assert SF.validate_semantic_frame(fd) == (True, "")


def test_t03_v21_rejects_missing_invalid_enum_and_oversize():
    base = _v21()
    assert SF.validate_semantic_frame(base)[0] is True
    # 缺失六个必填新字段
    for k in SF.V21_FIELDS:
        b = dict(base)
        del b[k]
        ok, _ = SF.validate_semantic_frame(b)
        assert ok is False, k
    bads = [
        dict(base, extra_field=1),
        dict(base, goal_action="bogus_action"),
        dict(base, slots={"time": "", "place": "", "object": "", "topic": ""}),
        dict(base, slots=dict(base["slots"], extra="x")),
        dict(base, slots=dict(base["slots"], time="x" * 41)),
        dict(base, slots=dict(base["slots"], action=1)),
        dict(base, intent={"qica_raw": "x", "mapped": "知识", "route_key_8": "知识"}),
        dict(base, intent=dict(base["intent"], source="llm")),
        dict(base, intent=dict(base["intent"], route_key_8="未知路由")),
        dict(base, intent=dict(base["intent"], qica_raw="x" * 81)),
        dict(base, executor=dict(base["executor"], capability_id="not_a_cap")),
        dict(base, executor=dict(base["executor"], mode="write")),
        dict(base, executor=dict(base["executor"], read_only=1)),
        dict(base, executor=dict(base["executor"], provider="PulseKnowledgeRetriever.py:117")),
        dict(base, executor=dict(base["executor"], provider="x:123")),
        dict(base, executor={"capability_id": "external_search", "provider": "p:x",
                             "mode": "read"}),
        dict(base, confidences={"intent_confidence": 0.5, "evidence_confidence": 0.5}),
        dict(base, confidences=dict(base["confidences"], intent_confidence=1.01)),
        dict(base, confidences=dict(base["confidences"], evidence_confidence=True)),
        dict(base, confidences=dict(base["confidences"], execution_confidence="0.5")),
        dict(base, uncertainties=["free_text"]),
        dict(base, uncertainties=["slot_missing:"]),
        dict(base, uncertainties=["ambiguous_intent"] * 7),
    ]
    for _b in bads:
        ok, why = SF.validate_semantic_frame(_b)
        assert ok is False, _b
    # 合法边界：6 条 uncertainties / 40 字槽位 / 0 与 1 置信度
    edge = dict(base, uncertainties=["low_intent_conf", "slot_missing:place",
                                     "ambiguous_intent", "executor_unavailable",
                                     "evidence_insufficient", "multi_goal"],
                slots=dict(base["slots"], topic="字" * 40),
                confidences={"intent_confidence": 0.0, "evidence_confidence": 1.0,
                             "execution_confidence": 0.0})
    assert SF.validate_semantic_frame(edge) == (True, "")


def test_t04_intent_capability_table_26_of_26_and_lookup_unsupported():
    assert len(ICT.INTENT_CAPABILITY_TABLE) == 26
    assert set(ICT.INTENT_CAPABILITY_TABLE) == set(ALL_INTENTS)
    for _it in ALL_INTENTS:
        _r = ICT.lookup(_it)
        assert _r["intent"] == _it and _r["primary_action"], (_it, _r)
        assert _r["primary_action"] in SF.GOAL_ACTIONS, (_it, _r)
        assert _r["route_key_8"] == SF._INTENT_TO_ROUTE[_it], (_it, _r)
        assert _r["status"] in ("available", "unsupported"), (_it, _r)
        assert all(c in CP.CAPABILITY_IDS for c in _r["capability_ids"]), (_it, _r)
    # 重点映射
    assert ICT.lookup("搜索获取")["primary_action"] == "external_search"
    assert ICT.lookup("搜索获取")["capability_ids"] == ["external_search"]
    assert ICT.lookup("任务执行")["primary_action"] == "tool_execute"
    assert ICT.lookup("时间日程")["primary_action"] == "dialogue_state_query"
    assert ICT.lookup("自我查询")["primary_action"] == "dialogue_state_query"
    assert ICT.lookup("知识查询")["status"] == "available"
    # 明确缺口/未映射 → unsupported
    assert ICT.lookup("子代理任务")["status"] == "unsupported"
    assert ICT.lookup("子代理任务")["capability_ids"] == []
    assert ICT.lookup("学习成长")["status"] == "unsupported"
    for _unk in ("不存在的意图XYZ", "", None):
        _r = ICT.lookup(_unk)
        assert _r["status"] == "unsupported" and _r["capability_ids"] == []
    assert ICT.is_supported("知识查询") is True
    assert ICT.is_supported("子代理任务") is False
    assert ICT.is_supported("不存在") is False


def test_t05_provider_stable_alias_one_to_one_and_plan_uses_alias():
    old_map = CP.PROVIDER_ALIAS_LEGACY
    assert isinstance(old_map, dict) and len(old_map) == 8
    assert set(CP._PROVIDERS) == set(CP.CAPABILITY_IDS)
    new_vals = list(CP._PROVIDERS.values())
    assert len(set(new_vals)) == 8, "provider 别名必须一一对应"
    assert set(old_map.values()) == set(new_vals)
    assert len(set(old_map.values())) == 8
    _alias_re = re.compile(r"^[a-z][a-z0-9_]*:[a-z][a-z0-9_]*$")
    for _cap, _new in CP._PROVIDERS.items():
        assert _alias_re.match(_new), (_cap, _new)
        assert ".py" not in _new and not re.search(r":\d+", _new)
        _old = CP.PROVIDER_ALIAS_LEGACY_REVERSE[_new]
        assert _old in old_map and CP.resolve_provider_alias(_old) == _new
        assert CP.resolve_provider_alias(_new) == _new
    assert CP._PROVIDERS["local_knowledge_retrieve"] == "pulse_knowledge_retriever:retrieve"
    assert CP.resolve_provider_alias("PulseKnowledgeRetriever.py:117") == \
        "pulse_knowledge_retriever:retrieve"
    # build_shadow_plan 实际输出已是稳定别名，旧行号字符串不再出现
    plan = CP.build_shadow_plan({"frame_id": "sf_m49434",
                                 "goals": [{"goal_id": "g1", "goal_type": "learn_about",
                                            "statement": "最近学习"}]})
    assert plan and len(plan["steps"]) == 2
    for _s in plan["steps"]:
        assert _s["provider"] in new_vals and _alias_re.match(_s["provider"]), _s
        assert ".py" not in _s["provider"]
    assert CP.validate_capability_plan(plan)[0] is True
