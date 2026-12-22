# -*- coding: utf-8 -*-
import copy
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from organs.brain import PulseAllAssistanceContract as C  # noqa: E402
from organs.brain import PulseSemanticComprehension as PSM  # noqa: E402
from nucleus.qica.IntentChannels import ALL_INTENTS, INTENT_TO_METHOD  # noqa: E402


def _method_enum():
    return list(PSM._r0_method_enum())


def _proposal_for(**llm_over):
    llm = {"intent": "概念解释", "confidence": 0.8,
           "method": "knowledge_retrieve", "paths": ["/知识"]}
    llm.update(llm_over)
    return C.build_semantic_proposal(
        correlation_id="cid-r0-test",
        local_value_before={"intent": "知识查询", "method": "knowledge_retrieve",
                            "paths": ["/知识"], "confidence": 0.2},
        llm_result=llm, provider="lung.analyze_semantics", model="m0",
        prompt_hash="", now=100.0)


def test_t1_contract_shape_and_external_unverified_iron_gate():
    assert C.SCHEMA_VERSION == "m493395_r0_v1"
    assert C.STAGE_SEMANTIC == "semantic_correction"
    assert C.MAX_PATHS == 3 and C.MAX_PROPOSAL_TEXT == 200
    p = _proposal_for()
    assert isinstance(p, dict)
    assert set(p) == set(C._FIXED_FIELDS) and len(p) == 16
    assert p["schema_version"] == "m493395_r0_v1"
    assert p["stage"] == "semantic_correction" and p["target"] == "PulseSemanticComprehension"
    assert p["external_unverified"] is True and p["applied"] is False
    assert p["reject_reason"] == "" and p["lesson_id"] == ""
    assert p["evidence_refs"] == [] and p["confidence"] == 0.8
    assert p["correlation_id"] == "cid-r0-test" and p["ts"] == 100.0
    assert p["local_value_before"] == {
        "intent": "知识查询", "method": "knowledge_retrieve",
        "paths": ["/知识"], "confidence": 0.2}
    assert set(p["proposal"]) <= set(C.STAGE_OP_ALLOWLIST["semantic_correction"])
    assert "replace_answer" not in p["proposal"] and "slots_add" not in p["proposal"]
    ok, why = C.validate_proposal_shape(p)
    assert ok is True and why == ""
    # external_unverified=False 构造/校验必须拒绝
    bad = dict(p); bad["external_unverified"] = False
    assert C.validate_proposal_shape(bad)[0] is False
    with pytest.raises(ValueError):
        C.ALLAssistanceProposal(
            schema_version=p["schema_version"], stage=p["stage"], target=p["target"],
            correlation_id=p["correlation_id"], ts=p["ts"],
            local_value_before=p["local_value_before"], proposal=p["proposal"],
            evidence_refs=p["evidence_refs"], confidence=p["confidence"],
            external_unverified=False)
    # 非法 op/stage shape 拒绝
    bad_op = copy.deepcopy(p); bad_op["proposal"]["unknown_op"] = {}
    assert C.validate_proposal_shape(bad_op) == (False, "op_not_allowed_for_stage")
    bad_stage = copy.deepcopy(p); bad_stage["stage"] = "draft_alternative"
    assert C.validate_proposal_shape(bad_stage) == (False, "op_not_allowed_for_stage")
    assert C.build_semantic_proposal(correlation_id="c", local_value_before={},
                                     llm_result=None) is None
    assert C.build_semantic_proposal(correlation_id="c", local_value_before={},
                                     llm_result="bad") is None


def test_t2_illegal_method_rejected_shape_and_arbitration():
    assert len(_method_enum()) == 9 and set(_method_enum()) == {
        "rule_reason", "knowledge_retrieve", "cognitive_compute", "deep_think",
        "multi_branch_deep_think", "multi_step_execute", "health_check",
        "meta_cognitive_report", "self_index"}
    p = _proposal_for(method="garbage_method_xyz")
    assert p["proposal"]["method_suggestion"]["method"] == "garbage_method_xyz"
    assert C.arbitrate_semantic_proposal(
        p, intent_enum=list(ALL_INTENTS), method_enum=_method_enum()
    ) == (False, "method_not_in_enum")
    # 通过 _r0_build_shadow：不消费、只影子、reject_reason 写契约
    r0 = PSM._r0_build_shadow(
        "cid-m", {"intent": "知识查询", "method": "knowledge_retrieve",
                  "paths": ["/知识"], "confidence": 0.2},
        {"intent": "概念解释", "confidence": 0.25,
         "method": "garbage_method_xyz", "paths": ["/知识"]},
        intent_enum=list(ALL_INTENTS), method_enum=_method_enum())
    assert r0["llm_applied"] is False and r0["llm_reject_reason"] == "method_not_in_enum"
    assert r0["llm_proposal"]["applied"] is False
    assert r0["llm_proposal"]["reject_reason"] == "method_not_in_enum"
    assert r0["llm_proposal"]["proposal"]["method_suggestion"]["method"] == "garbage_method_xyz"


def test_t3_illegal_paths_intent_confidence_rejected_and_valid_pass():
    m = _method_enum(); ie = list(ALL_INTENTS)
    for paths, expect in [
            (["/不存在的/路径/foo"], "paths_not_whitelisted"),
            (["/知识/a", "/知识/b", "/知识/c", "/知识/d"], "paths_not_whitelisted"),
            (["/自我/../x"], "paths_not_whitelisted"),
            (["/知识" + "x" * 130], "paths_not_whitelisted")]:
        p = _proposal_for(paths=paths)
        assert C.arbitrate_semantic_proposal(p, intent_enum=ie, method_enum=m) == (False, expect), paths
    p_ok = _proposal_for(paths=["/自我/架构", "/知识/技术"])
    assert C.arbitrate_semantic_proposal(p_ok, intent_enum=ie, method_enum=m) == (True, "")
    p_intent = _proposal_for(intent="不存在意图XYZ")
    assert C.arbitrate_semantic_proposal(p_intent, intent_enum=ie, method_enum=m) == (
        False, "intent_not_in_enum")
    p_conf = _proposal_for(confidence=1.5)
    assert C.arbitrate_semantic_proposal(p_conf, intent_enum=ie, method_enum=m) == (
        False, "confidence_out_of_range")
    p_nan = copy.deepcopy(p_ok); p_nan["confidence"] = float("nan")
    assert C.arbitrate_semantic_proposal(p_nan, intent_enum=ie, method_enum=m) == (
        False, "confidence_out_of_range")
    p_bool = copy.deepcopy(p_ok); p_bool["confidence"] = True
    assert C.arbitrate_semantic_proposal(p_bool, intent_enum=ie, method_enum=m) == (
        False, "confidence_out_of_range")
    # external False 在仲裁第一关被拒（枚举内）
    p_ext = copy.deepcopy(p_ok); p_ext["external_unverified"] = False
    ok, why = C.arbitrate_semantic_proposal(p_ext, intent_enum=ie, method_enum=m)
    assert ok is False and why in C.REJECT_REASONS and why == "external_source_unverified"


def _sem(local_intent="知识查询", local_method="knowledge_retrieve",
         local_paths=None, local_conf=0.20, llm=None):
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s.emits = []; s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0; s._low_confidence_count = 0
    s._sample_counter = 0; s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0; s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {
        "intent_type": local_intent, "suggested_method": local_method,
        "knowledge_paths": list(local_paths or ["/知识"]), "channel": "fast",
        "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: local_conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    class _Lung:
        model_name = "fake-semantic-model"
    s.lung = _Lung()
    return s


def _run(s):
    s.emits.clear(); s.logs.clear()
    r = s._on_semantic_classify({"content": "合成语义问题", "user_name": "小林",
                                 "correlation_id": f"cid-{time.time_ns()}"})
    p = [x[1] for x in s.emits if x[0] == PSM.QICAEvent.CLASSIFY_RESULT][-1]
    return r, p


def test_t4_legal_proposal_shadow_only_zero_behavior_change(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear(); PSM._R0_CONSUME_WARNED = False
    llm = {"intent": "概念解释", "confidence": 0.90,
           "method": "knowledge_retrieve", "paths": ["/知识"]}
    s = _sem(llm=llm)
    r, p = _run(s)
    # 主链旧行为保持：覆写成功（三闸通过）
    assert p["intent_type"] == "概念解释" and p["confidence"] == 0.90
    assert p["suggested_method"] == "knowledge_retrieve" and p["knowledge_paths"] == ["/知识"]
    assert p["qica_intent_raw_before_llm"] == "知识查询"
    assert p["llm_applied"] is False and p["llm_reject_reason"] == "R0_shadow_only"
    prop = p["llm_proposal"]
    assert prop and set(prop) == set(C._FIXED_FIELDS)
    assert prop["external_unverified"] is True and prop["applied"] is False
    assert prop["reject_reason"] == "R0_shadow_only"
    assert prop["model"] == "fake-semantic-model"
    assert prop["proposal"]["intent_candidates_add"][0]["intent"] == "概念解释"
    assert prop["proposal"]["method_suggestion"]["method"] == "knowledge_retrieve"
    assert prop["proposal"]["path_suggestion"]["paths"] == ["/知识"]
    # ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME=True 也不消费、行为零变化 + WARNING 留痕
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME", True, raising=False)
    s2 = _sem(llm=llm)
    r2, p2 = _run(s2)
    assert p2["intent_type"] == "概念解释" and p2["confidence"] == 0.90
    assert p2["llm_applied"] is False and p2["llm_reject_reason"] == "R0_shadow_only"
    assert any("ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME=True 被忽略" in x for x in s2.logs)
    # 返回 dict 原键不变（不含 R0 新键）
    assert set(r.keys()) >= {"status", "intent_type", "confidence", "llm_used"}
    assert "llm_proposal" not in r


def test_t5_gate_fail_llm_none_and_shadow_switch_off(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    # 三闸不过（conf_gap）：本地值保留，但影子提案仍记录
    llm_fail = {"intent": "概念解释", "confidence": 0.40,
                "method": "knowledge_retrieve", "paths": ["/知识"]}
    s = _sem(local_conf=0.50, llm=llm_fail)
    r, p = _run(s)
    assert p["intent_type"] == "知识查询" and p["confidence"] == 0.50
    assert p["suggested_method"] == "knowledge_retrieve"
    assert p["llm_proposal"] is not None and p["llm_applied"] is False
    assert p["llm_reject_reason"] == "R0_shadow_only"  # 仲裁通过但仅影子
    assert p["qica_intent_raw_before_llm"] == "知识查询"
    # LLM 失败/None：不生成提案
    s2 = _sem(llm=None)
    r2, p2 = _run(s2)
    assert p2["llm_proposal"] is None and p2["llm_applied"] is None
    assert p2["llm_reject_reason"] == ""
    assert p2["intent_type"] == "知识查询" and p2["confidence"] == 0.20
    # 影子开关关闭：无提案，旧覆盖行为仍按原逻辑（合法 LLM 仍覆写）
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    monkeypatch.setattr(config, "ENABLE_R0_PROPOSAL_SHADOW", False, raising=False)
    llm_ok = {"intent": "概念解释", "confidence": 0.9,
              "method": "knowledge_retrieve", "paths": ["/知识"]}
    s3 = _sem(llm=llm_ok)
    r3, p3 = _run(s3)
    assert p3["intent_type"] == "概念解释" and p3["confidence"] == 0.9
    assert p3["llm_proposal"] is None and p3["llm_applied"] is None
    assert p3["llm_reject_reason"] == ""
    # 非法 method 时主链三闸通过仍覆写旧行为；影子仲裁拒绝
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    monkeypatch.setattr(config, "ENABLE_R0_PROPOSAL_SHADOW", True, raising=False)
    llm_bad_m = {"intent": "概念解释", "confidence": 0.9,
                 "method": "garbage_method_xyz", "paths": ["/知识"]}
    s4 = _sem(local_conf=0.20, llm=llm_bad_m)
    # 闸门只看枚举/置信差，method 非法仍覆写（证明 R0 未改变旧行为）
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    r4, p4 = _run(s4)
    assert p4["intent_type"] == "概念解释"
    assert p4["llm_applied"] is False and p4["llm_reject_reason"] in C.REJECT_REASONS
    # conf_gap 三闸不过 + method 非法 => 影子拒绝 method_not_in_enum
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    llm_bad_m2 = {"intent": "概念解释", "confidence": 0.40,
                  "method": "garbage_method_xyz", "paths": ["/知识"]}
    s5 = _sem(local_conf=0.50, llm=llm_bad_m2)
    r5, p5 = _run(s5)
    assert p5["intent_type"] == "知识查询" and p5["confidence"] == 0.50
    assert p5["llm_reject_reason"] == "method_not_in_enum"
    assert p5["llm_proposal"]["proposal"]["method_suggestion"]["method"] == "garbage_method_xyz"


def test_t6_raw_before_llm_not_polluted(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    # 覆写成功：intent 从 A→B，但 raw_before 固定为 A
    llm_ok = {"intent": "概念解释", "confidence": 0.9,
              "method": "knowledge_retrieve", "paths": ["/知识"]}
    s = _sem(local_intent="身份确认", local_conf=0.20, llm=llm_ok)
    r, p = _run(s)
    assert p["intent_type"] == "概念解释"
    assert p["qica_intent_raw_before_llm"] == "身份确认"
    # 不覆写（/三闸不过）：二者一致
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    llm_low = {"intent": "概念解释", "confidence": 0.40,
               "method": "knowledge_retrieve", "paths": ["/知识"]}
    s2 = _sem(local_intent="身份确认", local_conf=0.50, llm=llm_low)
    r2, p2 = _run(s2)
    assert p2["intent_type"] == "身份确认"
    assert p2["qica_intent_raw_before_llm"] == "身份确认"


def test_t7_trace_fields_persisted_sanitized_and_no_proposal_leak(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    import config
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    from nucleus import dialogue_process_trace as tr
    tr._pending.clear()
    _r0p = PSM._r0_build_shadow(
        "cid-r0-test", {"intent": "知识查询", "method": "knowledge_retrieve",
                        "paths": ["/知识"], "confidence": 0.2},
        {"intent": "概念解释", "confidence": 0.8,
         "method": "knowledge_retrieve", "paths": ["/知识"]},
        intent_enum=list(ALL_INTENTS), method_enum=_method_enum())
    p = _r0p["llm_proposal"]
    assert p["external_unverified"] is True and _r0p["llm_reject_reason"] == "R0_shadow_only"
    from organs.brain.PulseCortex import PulseCortex
    cx = PulseCortex.__new__(PulseCortex)
    fields = cx._m49391_build_trace_fields(
        "知识查询", "知识", False,
        {"qica_intent_raw_before_llm": "知识查询", "llm_proposal": p,
         "llm_applied": False, "llm_reject_reason": "R0_shadow_only",
         "llm_used": True, "llm_gate_reason": "ok", "reject_shadow": False,
         "reject_reasons": [], "llm_shadow_intent": "概念解释"}, "")
    assert fields["qica_intent_raw_before_llm"] == "知识查询"
    assert fields["llm_proposal"] is p
    assert fields["llm_applied"] is False and fields["llm_reject_reason"] == "R0_shadow_only"
    tr.begin("r0-trace-cid", "RAW_USER_QUESTION_SHOULD_NOT_LEAK_INTO_PROPOSAL", "小林")
    tr.stamp("r0-trace-cid", **fields)
    tr.finish("r0-trace-cid", answer_preview="ok")
    rows = [json.loads(x) for x in open(tr.out_path(), encoding="utf-8") if x.strip()]
    row = [x for x in rows if x.get("correlation_id") == "r0-trace-cid"][-1]
    assert row["qica_intent_raw_before_llm"] == "知识查询"
    assert isinstance(row["llm_proposal"], dict)
    lp = row["llm_proposal"]
    assert set(lp) == set(C._FIXED_FIELDS)
    assert lp["external_unverified"] is True and lp["applied"] is False
    assert lp["reject_reason"] == "R0_shadow_only"
    assert lp["local_value_before"]["intent"] == "知识查询"
    assert lp["proposal"]["intent_candidates_add"][0]["intent"] == "概念解释"
    assert row["llm_applied"] is False and row["llm_reject_reason"] == "R0_shadow_only"
    # 新字段链不含用户问题原文（trace 既有 user_question 字段行为不变）
    assert "RAW_USER_QUESTION_SHOULD_NOT_LEAK_INTO_PROPOSAL" not in json.dumps(
        {k: row[k] for k in ("qica_intent_raw_before_llm", "llm_proposal",
                             "llm_applied", "llm_reject_reason")}, ensure_ascii=False)
    # 非 dict/非法 proposal 收敛为 None，不抛
    san = tr._sanitize({"llm_proposal": "bad", "llm_applied": "false",
                        "qica_intent_raw_before_llm": "x" * 100,
                        "llm_reject_reason": "y" * 100})
    assert san["llm_proposal"] is None and san["llm_applied"] is None
    assert len(san["qica_intent_raw_before_llm"]) == 40 and len(san["llm_reject_reason"]) == 64
    tr._pending.clear()


def test_t8_paths_explicit_nonlist_oversize_and_trace_markers():
    """★493.397补正：显式 paths 非 list / 截断前 >120 必须留痕并 paths_not_whitelisted。"""
    ie = list(ALL_INTENTS); me = _method_enum()
    local = {"intent": "知识查询", "method": "knowledge_retrieve",
             "paths": ["/知识"], "confidence": 0.2}
    base_llm = {"intent": "概念解释", "confidence": 0.8, "method": "knowledge_retrieve"}
    bad_samples = [
        ("str", {**base_llm, "paths": "/知识/技术"}),
        ("dict", {**base_llm, "paths": {"a": 1}}),
        ("oversize_knowledge", {**base_llm, "paths": ["/知识/" + "x" * 130]}),
        ("oversize_self", {**base_llm, "paths": ["/自我/" + "y" * 130]}),
        ("four_paths", {**base_llm, "paths": ["/知识/a", "/知识/b", "/知识/c", "/知识/d"]}),
    ]
    for name, llm in bad_samples:
        p = C.build_semantic_proposal(correlation_id=f"cid-{name}", local_value_before=local,
                                      llm_result=llm, now=1.0)
        got = C.arbitrate_semantic_proposal(p, intent_enum=ie, method_enum=me)
        assert got == (False, "paths_not_whitelisted"), (name, got)
        r0 = PSM._r0_build_shadow(f"cid-{name}", local, llm,
                                  intent_enum=ie, method_enum=me, now=1.0)
        assert r0["llm_applied"] is False
        assert r0["llm_reject_reason"] == "paths_not_whitelisted", (name, r0["llm_reject_reason"])
        assert r0["llm_proposal"]["reject_reason"] == "paths_not_whitelisted"
        ps = r0["llm_proposal"]["proposal"].get("path_suggestion") or {}
        if name in ("str", "dict"):
            assert ps.get("invalid_type") is True and ps.get("paths") == []
        if name.startswith("oversize"):
            assert ps.get("oversize") is True
            assert len(ps["paths"][0]) <= 120
        if name == "four_paths":
            assert ps.get("overflow") is True
        # 不得保存超长原文/非法原文
        dumped = json.dumps(r0["llm_proposal"], ensure_ascii=False)
        assert "x" * 121 not in dumped and "y" * 121 not in dumped
        assert "/知识/技术" not in dumped and '"a": 1' not in dumped
    # 恰好 120 字符合法边界 + 合法 2 路径 → (True, "")
    p120 = C.build_semantic_proposal(
        correlation_id="cid-120", local_value_before=local,
        llm_result={**base_llm, "paths": ["/知识/" + "x" * 116]}, now=1.0)
    assert len("/知识/" + "x" * 116) == 120
    assert C.arbitrate_semantic_proposal(p120, intent_enum=ie, method_enum=me) == (True, "")
    r0_120 = PSM._r0_build_shadow(
        "cid-120", local, {**base_llm, "paths": ["/知识/" + "x" * 116]},
        intent_enum=ie, method_enum=me, now=1.0)
    assert r0_120["llm_applied"] is False and r0_120["llm_reject_reason"] == "R0_shadow_only"
    p_two = _proposal_for(paths=["/自我/架构", "/知识/技术"])
    assert C.arbitrate_semantic_proposal(p_two, intent_enum=ie, method_enum=me) == (True, "")
    # 缺省 paths 键仍不拒绝
    no_paths = {k: v for k, v in base_llm.items() if k != "paths"}
    p_np = C.build_semantic_proposal(correlation_id="cid-np", local_value_before=local,
                                     llm_result=no_paths, now=1.0)
    assert "path_suggestion" not in p_np["proposal"]
    assert C.arbitrate_semantic_proposal(p_np, intent_enum=ie, method_enum=me) == (True, "")
    r0_np = PSM._r0_build_shadow("cid-np", local, no_paths,
                                 intent_enum=ie, method_enum=me, now=1.0)
    assert r0_np["llm_applied"] is False and r0_np["llm_reject_reason"] == "R0_shadow_only"
    # trace._sanitize 保留 16 字段/标记/拒绝原因；不泄露 >120 原串
    from nucleus import dialogue_process_trace as tr
    for llm, marker in [
            ({**base_llm, "paths": "/知识/技术"}, "invalid_type"),
            ({**base_llm, "paths": ["/知识/" + "x" * 130]}, "oversize")]:
        rr = PSM._r0_build_shadow("cid-tr", local, llm,
                                  intent_enum=ie, method_enum=me, now=1.0)
        san = tr._sanitize({"llm_proposal": rr["llm_proposal"],
                            "llm_reject_reason": rr["llm_reject_reason"],
                            "llm_applied": False})
        lp = san["llm_proposal"]
        assert isinstance(lp, dict) and set(lp) == set(C._FIXED_FIELDS)
        assert lp["external_unverified"] is True and lp["applied"] is False
        assert lp["reject_reason"] == "paths_not_whitelisted"
        assert lp["proposal"]["path_suggestion"].get(marker) is True
        assert san["llm_reject_reason"] == "paths_not_whitelisted"
        assert san["llm_applied"] is False
        _txt = json.dumps(san, ensure_ascii=False)
        assert "x" * 121 not in _txt
        assert "RAW_USER_QUESTION_SHOULD_NOT_APPEAR" not in _txt
