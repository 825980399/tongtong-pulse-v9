# -*- coding: utf-8 -*-
"""★493.430 A164 白名单别名扩展（G3：正确影子路径放行，安全校验不绕过）。

真实调用 valid_path / 契约仲裁 / 语义解析三处；switch 默认关，tmp/纯函数无生产写入。
"""
from __future__ import annotations

import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import knowledge_paths as KP
from nucleus import semantic_frame_v2 as SF
from nucleus.qica.IntentChannels import ALL_INTENTS, INTENT_DEFAULT_PATHS, INTENT_TO_METHOD
from organs.brain import PulseAllAssistanceContract as C
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as PSC

_ALIASES = (
    ("/实时信息/天气", "/知识/实时信息/天气"),
    ("/地理/城市/郑州", "/知识/地理/城市/郑州"),
    ("/地理位置/郑州", "/知识/地理/郑州"),
)


def _method_enum():
    return tuple(dict.fromkeys(INTENT_TO_METHOD.values()))


def _contract_arbitrate(paths):
    p = C.build_semantic_proposal(
        correlation_id="cid-493430",
        local_value_before={"intent": "知识查询", "method": "knowledge_retrieve",
                            "paths": ["/知识"], "confidence": 0.2},
        llm_result={"intent": "概念解释", "confidence": 0.9,
                    "method": "knowledge_retrieve", "paths": list(paths)}, now=1.0)
    return C.arbitrate_semantic_proposal(p, intent_enum=list(ALL_INTENTS),
                                         method_enum=_method_enum())


def _semantic_parse(paths):
    o = PSC.__new__(PSC)
    o._log = lambda *a, **k: None
    reply = json.dumps({"intent": "概念解释", "method": "knowledge_retrieve",
                        "paths": list(paths), "confidence": 0.9}, ensure_ascii=False)
    return o._parse_llm_response(reply, "请帮我查一下郑州天气")


def test_t01_alias_paths_allowed_when_switch_on_and_off_rollback():
    _orig_sw = config.KNOWLEDGE_PATH_ALIAS_V2
    try:
        # 开关关：旧 11 根白名单，别名路径仍 False
        config.KNOWLEDGE_PATH_ALIAS_V2 = False
        for _p, _mapped in _ALIASES:
            assert KP.valid_path(_p) is False, _p
            assert KP.resolve_path_alias(_p) == _p
        assert KP.CANONICAL_PATH_ROOTS == (
            "/身份", "/知识", "/技术", "/自我", "/本能",
            "/社会", "/自我理解", "/综合", "/时间", "/反思", "/推导")
        # 开关开：别名归一后通过
        config.KNOWLEDGE_PATH_ALIAS_V2 = True
        for _p, _mapped in _ALIASES:
            assert KP.valid_path(_p) is True, _p
            assert KP.resolve_path_alias(_p) == _mapped, (_p, KP.resolve_path_alias(_p))
            assert KP.valid_path(_mapped) is True, _mapped
        # 11 根不变；安全保留根仍不可用
        assert KP.CANONICAL_PATH_ROOTS == (
            "/身份", "/知识", "/技术", "/自我", "/本能",
            "/社会", "/自我理解", "/综合", "/时间", "/反思", "/推导")
        for _rp in KP.DESIGN_RESERVED_PATH_ROOTS:
            assert KP.valid_path(_rp) is False, _rp
        assert KP.valid_path("/知识") is True and KP.valid_path("/实时信息") is True
    finally:
        config.KNOWLEDGE_PATH_ALIAS_V2 = _orig_sw


def test_t02_alias_does_not_bypass_security_checks():
    _orig_sw = config.KNOWLEDGE_PATH_ALIAS_V2
    config.KNOWLEDGE_PATH_ALIAS_V2 = True
    try:
        _bad = (
            "/实时信息/../自我", "/实时信息//天气", "/地理/../身份", "/地理//城市",
            "/地理位置/../自我", "/实时信息/" + "x" * 130, "/地理/" + "x" * 130,
            "实时信息/天气", "地理/城市/郑州", "/实时信息x/天气", "/地理信息/郑州",
            "/实时信息", None, "", "/", ["/实时信息/天气"], {"p": "/地理/城市/郑州"},
        )
        for _b in _bad:
            if _b in ("/实时信息",):
                continue
            assert KP.valid_path(_b) is False, _b
        # 非法片段原样保留（不折叠 //、不解析 ..）
        assert KP.normalize_path("/实时信息/../自我") == "/实时信息/../自我"
        assert KP.normalize_path("/地理//城市/") == "/地理//城市"
        assert KP.MAX_PATH_LEN == 120 and KP.MAX_PATHS == 3
        # 超长但含别名前缀仍拒
        _long = "/实时信息/" + "x" * 125
        assert len(_long) > KP.MAX_PATH_LEN and KP.valid_path(_long) is False
    finally:
        config.KNOWLEDGE_PATH_ALIAS_V2 = _orig_sw


def test_t03_three_validation_sites_consistent_and_consume_untouched():
    assert config.ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME is False
    _orig_sw = config.KNOWLEDGE_PATH_ALIAS_V2
    try:
        # 关闭时三处一致拒绝
        config.KNOWLEDGE_PATH_ALIAS_V2 = False
        for _p, _ in _ALIASES:
            assert KP.valid_path(_p) is False
            assert _contract_arbitrate([_p]) == (False, "paths_not_whitelisted")
            assert _semantic_parse([_p]) is None
            _cls = {"intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
                    "knowledge_paths": [_p], "confidence": 0.8,
                    "semantic_mapping_version": "v1_20261219"}
            _f = SF.build_semantic_frame(raw_text="请帮我查一下郑州天气", cid="c-430-0",
                                         classification=_cls, now=1.0)
            assert _f and _f.get("would_reject_reason") == "paths_not_whitelisted", _p
        config.KNOWLEDGE_PATH_ALIAS_V2 = True
        for _p, _ in _ALIASES:
            assert KP.valid_path(_p) is True, _p
            assert _contract_arbitrate([_p]) == (True, ""), _p
            _parsed = _semantic_parse([_p])
            assert isinstance(_parsed, dict) and _parsed.get("paths") == [_p], _parsed
            # 旧 knowledge_paths 输入 / 默认路径原值不被改写
            assert KP.valid_path(INTENT_DEFAULT_PATHS["知识查询"][0]) is True
            _cls = {"intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
                    "knowledge_paths": [_p], "confidence": 0.8,
                    "semantic_mapping_version": "v1_20261219"}
            _f = SF.build_semantic_frame(raw_text="请帮我查一下郑州天气", cid="c-430-1",
                                         classification=_cls, now=1.0)
            assert _f and "would_reject_reason" not in _f, _p
            assert _cls["knowledge_paths"] == [_p]
        # 非法路径在三处仍一致拒绝
        for _bad in ("/实时信息/../自我", "/地理//城市", "/实时信息/" + "x" * 130):
            assert KP.valid_path(_bad) is False
            assert _contract_arbitrate([_bad])[0] is False
            assert _semantic_parse([_bad]) is None
    finally:
        config.KNOWLEDGE_PATH_ALIAS_V2 = _orig_sw


def test_t04_alias_switch_boolean_and_roots_documented():
    assert isinstance(config.KNOWLEDGE_PATH_ALIAS_V2, bool)
    assert KP.KNOWLEDGE_PATH_ALIAS_VERSION == "v2"
    assert len(KP.CANONICAL_PATH_ROOTS) == 11
    assert "/实时信息" not in KP.CANONICAL_PATH_ROOTS
    assert "/地理" not in KP.CANONICAL_PATH_ROOTS
