# -*- coding: utf-8 -*-
import json
import logging
import threading
import time
from collections import deque
from types import SimpleNamespace

import pytest

from nucleus import semantic_frame_v2 as SF
from nucleus import dialogue_state_view as DV
from nucleus import request_arbitrator as RA
from nucleus import capability_plan as CP


def _cls(**over):
    d = {"intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
         "knowledge_paths": ["/知识"], "confidence": 0.8,
         "semantic_mapping_version": "v1_20261219"}
    d.update(over); return d


def _valid_frame(**over):
    f = SF.build_semantic_frame(
        raw_text="你最近在学习什么，同时分析一下你的推理逻辑哪里存在缺陷",
        cid="dlg:6", classification=_cls(), now=1797744000.0)
    assert f
    if over:
        f = dict(f)
        f.update(over)
    return f


def test_t1_schema_positive_and_negative():
    f = _valid_frame()
    ok, why = SF.validate_semantic_frame(f)
    assert ok is True and why == "", why
    # Frame 反例
    bads = [
        dict(f, frame_id="sf_xyz"), dict(f, goals=[]),
        dict(f, goals=[{"goal_id": "g1", "goal_type": "learn_about", "statement": "a"}] * 5),
        dict(f, extra_key=1),
        dict(f, compat=dict(f["compat"], suggested_method="bad_method")),
        dict(f, compat=dict(f["compat"], route_key_8="未知路由")),
        dict(f, compat=dict(f["compat"], paths=["/不在白名单/foo"])),
        dict(f, compat=dict(f["compat"], extra_paths=[]) ),
        dict(f, compat=dict(f["compat"], extra=1)),
        dict(f, speech_act="not_act"),
        dict(f, goals=[{"goal_id": "xx1", "goal_type": "chat", "statement": "q"}]),
    ]
    for b in bads:
        assert SF.validate_semantic_frame(b)[0] is False, b
    # 非法 method/paths 构建只记 would_reject_reason，不改 compat 原值
    fb = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c",
                                 classification=_cls(suggested_method="garbage_method_xyz",
                                                     knowledge_paths=["/bad/path"]), now=1.0)
    assert fb["would_reject_reason"] == "method_not_in_enum"
    assert fb["compat"]["suggested_method"] == "garbage_method_xyz"
    assert "would_reject_reason" in fb
    # ★493.405 11 规范根 + 段边界：非法路径（含 reserved/..///超长）全拒
    for badp in ("/bad/path", "/不存在", "/对话管理", "/自我认知", "/知识x",
                 "/知识/../自我", "/知识//创新", "", "/知识/" + "x" * 130):
        fp = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c",
                                     classification=_cls(suggested_method="knowledge_retrieve",
                                                         knowledge_paths=[badp]), now=1.0)
        assert fp["would_reject_reason"] == "paths_not_whitelisted", badp
        assert "paths" not in fp["compat"]
        assert set(fp["compat"]) == {"qica_intent", "route_key_8", "suggested_method",
                                     "confidence", "semantic_mapping_version"}
        assert SF.validate_semantic_frame(fp)[0] is True
    # 合法 11 规范根与代表叶（尾斜杠经 normalize）不产生拒因，compat 仍 5 键
    for okp in ("/身份/自我", "/知识", "/知识/创新", "/技术", "/技术/架构", "/自我",
                "/自我/架构", "/自我/状态", "/本能", "/社会", "/自我理解/代码", "/综合",
                "/时间", "/反思/认知反思/", "/推导/自主推导/"):
        fp_ok = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c",
                                        classification=_cls(knowledge_paths=[okp]), now=1.0)
        assert "would_reject_reason" not in fp_ok, okp
        assert set(fp_ok["compat"]) == {"qica_intent", "route_key_8", "suggested_method",
                                        "confidence", "semantic_mapping_version"}
    # 默认 /知识 普通帧不再带 reject reason，compat 无 paths
    fn = SF.build_semantic_frame(raw_text="分析你的推理逻辑缺陷", cid="c", classification=_cls(), now=1.0)
    assert "would_reject_reason" not in fn and "paths" not in fn["compat"]
    # DialogueStateView 正反例
    v = DV.build_dialogue_state_view(cid="dlg:1", snapshot={
        "last_turn": {"question": "技术架构了解多少？", "answer_preview": "分层协作",
                      "finished": True, "method": "qica_knowledge", "answer_source": "local"},
        "queued_count": 1})
    assert DV.validate_dialogue_state_view(v)[0] is True
    for bad_as in ("unknown", "local_fallback", "other"):
        vb = {"schema_version": DV.SCHEMA_VERSION, "cid": "x", "state_freshness_ms": 1.0,
              "last_turn": {"answer_preview": "a", "answer_source": bad_as}, "queued_count": 0}
        assert DV.validate_dialogue_state_view(vb)[0] is False
    # RequestArbitrator 正反例
    arb = RA.arbitrate_request(f, None)
    assert RA.validate_request_arbitration(arb)[0] is True
    assert RA.validate_request_arbitration(dict(arb, shadow=False))[0] is False
    assert RA.validate_request_arbitration(dict(arb, reasons="bad"))[0] is False
    # CapabilityPlan 正反例
    plan = CP.build_shadow_plan(f)
    assert plan and CP.validate_capability_plan(plan)[0] is True
    bad_caps = [
        dict(plan, plan_id="cp_wrong"),
        dict(plan, steps=[]),
        dict(plan, steps=[dict(plan["steps"][0], capability_id="bad_cap")]),
        dict(plan, steps=[dict(plan["steps"][0], timeout_ms=5001)]),
        dict(plan, steps=[dict(plan["steps"][0], max_attempts=3)]),
        dict(plan, steps=[dict(plan["steps"][0], on_failure="bad")]),
    ]
    for b in bad_caps:
        assert CP.validate_capability_plan(b)[0] is False, b


def test_t2_dual_goal_no_collapse_and_plan_two_goals():
    f = SF.build_semantic_frame(
        raw_text="曈曈你最近在学习什么，你能分析一下你的推理逻辑哪里存在缺陷",
        cid="dlg:dual", classification=_cls(intent_type="元认知报告"), now=1797744000.0)
    assert f and len(f["goals"]) >= 2
    gtypes = [g["goal_type"] for g in f["goals"]]
    assert "learn_about" in gtypes and "analyze_defect" in gtypes, gtypes
    assert len({g["goal_id"] for g in f["goals"]}) == len(f["goals"])
    ev = {}
    for n in f["evidence_needs"]:
        ev.setdefault(n["goal_id"], set()).add(n["evidence_type"])
    gl = [g for g in f["goals"] if g["goal_type"] == "learn_about"][0]["goal_id"]
    ga = [g for g in f["goals"] if g["goal_type"] == "analyze_defect"][0]["goal_id"]
    assert {"local_knowledge", "experience_pool"} <= ev[gl]
    assert {"self_review", "code_index"} <= ev[ga]
    plan = CP.build_shadow_plan(f)
    assert plan and len(plan["steps"]) >= 2 and len(plan["steps"]) <= 4
    assert {s["goal_id"] for s in plan["steps"]} >= {gl, ga}
    assert plan["plan_id"] == "cp_" + f["frame_id"]
    assert plan["status"] == "shadow_ready"
    assert all(s["capability_id"] in CP.CAPABILITY_IDS for s in plan["steps"])


def test_t3_dialogue_state_meta_shadow_and_normal_not_hijacked():
    v = DV.build_dialogue_state_view(cid="dlg:6", snapshot={
        "last_turn": {"question": "你对技术架构了解多少？",
                      "answer_preview": "技术架构分为感知层与认知层",
                      "finished": True, "method": "meta_cognitive_report",
                      "source": "cortex"},
        "queued_count": 0, "in_flight": None})
    assert v["last_turn"]["finished"] is True
    assert v["last_turn"]["answer_source"] == "local"
    f = SF.build_semantic_frame(
        raw_text="刚才那轮回答完了吗？", cid="dlg:6", classification=_cls(intent_type="状态查询"),
        dialogue_state_view=v, now=1797744000.0)
    assert f["speech_act"] == "followup"
    assert any(r["resolved_to"] in ("last_turn.answer_preview", "last_turn.finished")
               for r in f["context_refs"])
    arb = RA.arbitrate_request(f, v)
    assert arb["shadow"] is True
    assert arb["would_handler"] == "dialogue_state_query"
    assert arb["handled_by"] == "dialogue_state_query"
    rej = " ".join(str(x) for x in arb["rejected_candidates"])
    for need in ("simple_query_local", "force_deep_think", "simple_logic"):
        assert need in rej, (need, arb)
    # 正常“刚才学了什么/昨天新增了什么”不被标成 dialogue_state_query
    for q in ("刚才学了什么", "昨天新增了什么"):
        fn = SF.build_semantic_frame(raw_text=q, cid="dlg:n", classification=_cls(), now=1.0)
        assert fn["speech_act"] != "followup" or not fn["context_refs"]
        an = RA.arbitrate_request(fn, v)
        assert an["would_handler"] != "dialogue_state_query" and an["handled_by"] != "dialogue_state_query"
    # finished 由 stage 派生 + answer_source 非法→None（不输出 unknown/local_fallback）
    v2 = DV.build_dialogue_state_view(cid="c2", trace_row={"stage": "finished", "answer_preview": "答"})
    assert v2["last_turn"]["finished"] is True
    v3 = DV.build_dialogue_state_view(cid="c3", snapshot={"answer_source": "unknown",
                                                        "answer_preview": "a"})
    assert v3["last_turn"]["answer_source"] is None
    assert DV.validate_dialogue_state_view(v3)[0] is True
    # ★补正：View 只读过滤 TTL，不 pop 修改传入容器
    _container = {"stale": time.time() - 999.0, "live": time.time()}
    _c = SimpleNamespace(_m387_user_turn_open=_container, _dialog_output_done_set=set(),
                         _pending_inner_world={}, _dialog_queue=deque(), _pending_messages={})
    v_ro = DV.build_dialogue_state_view(cid="c-ro", cortex=_c, now=time.time())
    assert "stale" in _container and "live" in _container  # 不得被 pop
    assert v_ro["in_flight"] is not None and v_ro["in_flight"]["cid"] == "live"


def test_t4_current_priority_order_and_detectors_unchanged():
    order = RA.current_detector_order()
    names = [n for _, n in order]
    assert names[:3] == ["simple_query_local", "complaint_correction", "pure_emotion"]
    assert (95, "force_deep_think") in order and (80, "meta_cognitive_report") in order
    assert (75, "long_term_evolution") in order
    # 非数值单调 44 composite → 42 symbolic → 44 cognitive，数组先后 tie-break 不变
    i_comp = names.index("composite_logic")
    i_sym = names.index("symbolic_reason")
    i_cog = names.index("cognitive_operator")
    assert i_comp < i_sym < i_cog and order[i_comp][0] == 44 and order[i_sym][0] == 42 and order[i_cog][0] == 44
    assert order[i_cog - 1][1] == "symbolic_reason"
    assert (85, "meta_cognitive_report") not in order  # 终稿85不进现行链
    # 源码 _detectors 数组仍与当前数组同序
    import inspect
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    src = inspect.getsource(PulseInnerWorld._ir_run_detectors)
    pos = [src.index(f"self._detect_{n}") for n in
           ("simple_query_local", "complaint_correction", "force_deep_think",
            "meta_cognitive_report", "long_term_evolution", "simple_logic",
            "composite_logic", "symbolic_reason", "cognitive_operator")]
    assert pos == sorted(pos)
    # 候选 tie-break：按数组顺序（cognitive 44 在 composite 44 后），而非按 name/priority 重排
    f = SF.build_semantic_frame(raw_text="分析你的推理逻辑", cid="c4", classification=_cls(), now=1.0)
    a = RA.arbitrate_request(f, None, detector_candidates=[
        {"name": "cognitive_operator", "matched": True},
        {"name": "composite_logic", "matched": True}])
    assert a["handled_by"] == "composite_logic"  # composite 在数组更前（虽然同名优先级相同）


def test_t5_switches_all_off_no_behavior_change_and_on_only_adds_shadow(monkeypatch):
    import config
    from organs.brain import PulseSemanticComprehension as PSM
    # 最小真实 Semantic 入口
    def _sem():
        s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
        s.emits = []; s.logs = []
        s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
        s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
        s._claim_classify_once = lambda cid: True
        s._classify_count = 0; s._low_confidence_count = 0
        s._sample_counter = 0; s._sample_count = 0
        s._confidence_threshold = 0.7; s._high_confidence_sample_rate = 0.0; s._sample_interval = 10
        s._m338_local_intent = lambda r: r.get("intent_type", "")
        s._m355_is_self_eval = lambda c: False
        s._record_lesson = lambda *a, **k: None
        s._record_semantic_override = lambda *a, **k: None
        s._get_intent_enum = lambda: ["身份确认", "知识查询", "概念解释", "技术推理", "状态查询",
                                      "元认知报告", "自我查询", "自我查询"] + [
            x for x in __import__("nucleus.qica.IntentChannels", fromlist=["ALL_INTENTS"]).ALL_INTENTS
            if x not in ("身份确认", "知识查询", "概念解释", "技术推理", "状态查询", "元认知报告", "自我查询")]
        s._local_classify = lambda *a, **k: {
            "intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
            "knowledge_paths": ["/知识"], "channel": "fast", "wake_organs": ["mouth"]}
        s._calculate_confidence = lambda *a, **k: 0.20
        s._call_llm_for_semantics = lambda *a, **k: None
        s.lung = None
        return s
    def _run(s, q):
        s.emits.clear()
        r = s._on_semantic_classify({"content": q, "user_name": "小林",
                                     "correlation_id": f"dlg:t5-{time.time_ns()}"})
        return r, [x[1] for x in s.emits if "classify" in str(x[0]).lower()][-1]
    # 全关
    for flag in ("ENABLE_M49401_SEMANTIC_FRAME", "ENABLE_M49401_DIALOGUE_STATE_VIEW",
                 "ENABLE_M49401_REQUEST_ARBITRATOR", "ENABLE_M49401_PROPOSAL_CONSUME",
                 "ENABLE_M49401_CAPABILITY_PLAN", "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST",
                 "ENABLE_M49401_LEGS_LOG_QUERY"):
        assert getattr(config, flag) is False, flag
    monkeypatch.setattr(config, "ENABLE_M49401_SEMANTIC_FRAME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_CAPABILITY_PLAN", False, raising=False)
    q = "曈曈你最近在学习什么，同时分析一下你的推理逻辑哪里存在缺陷"
    r_off, p_off = _run(_sem(), q)
    assert "semantic_frame_digest" not in p_off and "capability_plan_digest" not in p_off
    assert p_off["intent_type"] == "知识查询" and r_off["intent_type"] == "知识查询"
    # 全开影子：旧字段完全相等，仅多影子摘要
    monkeypatch.setattr(config, "ENABLE_M49401_SEMANTIC_FRAME", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_CAPABILITY_PLAN", True, raising=False)
    r_on, p_on = _run(_sem(), q)
    assert r_on == r_off
    for k in ("intent_type", "suggested_method", "knowledge_paths", "confidence",
              "llm_used", "llm_reason", "reject_shadow", "reject_reasons",
              "llm_gate_reason", "llm_shadow_intent", "qica_intent_raw_before_llm",
              "llm_proposal", "llm_applied", "llm_reject_reason", "source", "channel"):
        assert p_on[k] == p_off[k], k
    assert p_on.get("semantic_frame_digest") and len(p_on["semantic_frame_digest"]) <= 200
    assert p_on.get("capability_plan_digest") and len(p_on["capability_plan_digest"]) <= 200
    assert "semantic_frame_digest" not in p_off and "capability_plan_digest" not in p_off


def test_t6_exception_degrade_no_raise_old_fields_intact(monkeypatch):
    import config
    from nucleus import semantic_frame_v2 as SFM
    # 纯函数异常路径
    _orig_b = SFM.build_semantic_frame
    monkeypatch.setattr(SFM, "build_semantic_frame", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    import organs.brain.PulseSemanticComprehension as PSM
    # 复用 T5 风格最小入口
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s.emits = []; s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0; s._low_confidence_count = 0; s._sample_counter = 0; s._sample_count = 0
    s._confidence_threshold = 0.7; s._high_confidence_sample_rate = 0.0; s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    from nucleus.qica.IntentChannels import ALL_INTENTS
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {"intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
                                         "knowledge_paths": ["/知识"], "channel": "fast", "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: 0.2
    s._call_llm_for_semantics = lambda *a, **k: None
    s.lung = None
    monkeypatch.setattr(config, "ENABLE_M49401_SEMANTIC_FRAME", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_CAPABILITY_PLAN", True, raising=False)
    r = s._on_semantic_classify({"content": "分析一下推理逻辑缺陷", "user_name": "小林",
                                 "correlation_id": "dlg:err"})
    p = [x[1] for x in s.emits if "classify" in str(x[0]).lower()][-1]
    assert r["intent_type"] == "知识查询" and p["intent_type"] == "知识查询"
    assert "semantic_frame_digest" not in p and "capability_plan_digest" not in p
    assert any("[493.403][WP-A]" in x for x in s.logs)
    # trace sanitize 非法字段：丢弃+短 error，旧字段完好
    from nucleus import dialogue_process_trace as TR
    row = TR._sanitize({"correlation_id": "e", "intent": "知识", "semantic_frame_digest": 123,
                        "dialogue_state_digest": "bad", "arbitration": 7,
                        "capability_plan_digest": {"x": 1}})
    for k in ("semantic_frame_digest", "dialogue_state_digest", "arbitration", "capability_plan_digest"):
        assert k not in row, k
    assert row["intent"] == "知识" and row["correlation_id"] == "e"
    assert row["shadow_error"] and len(row["shadow_error"]) <= 200


def test_t7_privacy_truncation_and_stale():
    long_q = "分析推理逻辑缺陷" * 100
    f = SF.build_semantic_frame(raw_text=long_q, cid="dlg:long", classification=_cls(), now=1.0)
    assert f and len(f["raw_text"]) <= 500
    ok, _ = SF.validate_semantic_frame(f)
    assert ok
    d = SF.semantic_frame_digest(f, max_len=200)
    assert isinstance(d, str) and len(d) <= 200
    # 超长 answer_preview → view≤120，digest≤80
    v = DV.build_dialogue_state_view(cid="dlg:long", snapshot={
        "last_turn": {"question": "问" * 300, "answer_preview": "答" * 300,
                      "finished": True, "method": "m" * 200},
        "last_evidence_ids": ["ev-%d" % i for i in range(9)],
        "queued_count": 9}, elapsed_ms=250.0)
    assert len(v["last_turn"]["question"]) <= 120
    assert len(v["last_turn"]["answer_preview"]) <= 120
    assert v["stale"] is True and v["state_freshness_ms"] == 250.0
    assert v["queued_count"] == 5 and len(v["last_evidence_ids"]) <= 5
    assert len(v["last_error"]) <= 200 and "stale" in v["last_error"]
    vd = DV.dialogue_state_digest(v)
    assert len(vd["answer_preview"]) <= 80
    assert len(vd["last_turn"]["answer_preview"]) <= 80
    assert "答" * 121 not in json.dumps(vd, ensure_ascii=False)
    # 快速视图不标 stale；注入耗时>200 标 stale
    v_fast = DV.build_dialogue_state_view(cid="c", snapshot={}, elapsed_ms=1.0)
    assert v_fast["stale"] is False
    # 仲裁超长 reasons/rejected 经 trace sanitize 每项≤100
    arb = {"schema_version": RA.SCHEMA_VERSION, "would_handler": "x" * 200,
           "handled_by": "y" * 200, "shadow": True,
           "reasons": [{"priority": 3, "rule": "r" * 200, "matched": "m" * 200}] * 2,
           "rejected_candidates": ["z" * 300] * 2}
    from nucleus import dialogue_process_trace as TR
    row = TR._sanitize({"correlation_id": "c", "arbitration": arb,
                        "capability_plan_digest": "p" * 500,
                        "semantic_frame_digest": "s" * 500})
    assert len(row["semantic_frame_digest"]) <= 200 and len(row["capability_plan_digest"]) <= 200
    assert all(len(str(x)) <= 100 for x in row["arbitration"]["reasons"])
    assert all(len(x) <= 100 for x in row["arbitration"]["rejected_candidates"])
    assert len(row["arbitration"]["would_handler"]) <= 64
    assert "不会出现完整对话全文" not in json.dumps(row, ensure_ascii=False)


def test_t8_no_provider_or_tool_execution(monkeypatch):
    calls = []
    def _boom(*a, **k):
        calls.append(1); raise AssertionError("shadow must not call providers/tools")
    # 常见 provider/tool 入口均不应被影子纯函数触碰
    try:
        from nucleus.reasoning.PulseKnowledgeRetriever import PulseKnowledgeRetriever
        monkeypatch.setattr(PulseKnowledgeRetriever, "retrieve", _boom, raising=False)
    except Exception as _e_imp1:
        logging.getLogger(__name__).debug("spy import skip: %s", type(_e_imp1).__name__)
    try:
        from organs.motor.ToolRegistry import ToolRegistry
        monkeypatch.setattr(ToolRegistry, "execute", _boom, raising=False)
    except Exception as _e_imp2:
        logging.getLogger(__name__).debug("spy import skip: %s", type(_e_imp2).__name__)
    f = SF.build_semantic_frame(raw_text="你最近在学习什么，分析你的推理逻辑哪里存在缺陷",
                                cid="dlg:spy", classification=_cls(), now=1.0)
    plan = CP.build_shadow_plan(f)
    arb = RA.arbitrate_request(f, None)
    assert calls == [] and plan and arb["shadow"] is True
    assert all(s["on_failure"] == "fallback_truthful_gap" for s in plan["steps"])
    assert all(s["read_only"] is True for s in plan["steps"])


def test_t9_real_entry_wiring_trace_gets_digests_and_behavior_unchanged(tmp_path, monkeypatch):
    import config
    from nucleus import dialogue_process_trace as TR
    from nucleus.const import QICAEvent, MouthEvent
    from nucleus.qica.IntentChannels import ALL_INTENTS
    from organs.brain import PulseSemanticComprehension as PSM
    from organs.brain.PulseCortex import PulseCortex
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    for flag in ("ENABLE_M49401_SEMANTIC_FRAME", "ENABLE_M49401_DIALOGUE_STATE_VIEW",
                 "ENABLE_M49401_REQUEST_ARBITRATOR", "ENABLE_M49401_CAPABILITY_PLAN"):
        monkeypatch.setattr(config, flag, True, raising=False)
    # 1) Semantic 真实入口产出 frame digest + capability plan digest（主链旧字段不变）
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s.emits = []; s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0; s._low_confidence_count = 0; s._sample_counter = 0; s._sample_count = 0
    s._confidence_threshold = 0.7; s._high_confidence_sample_rate = 0.0; s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {
        "intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
        "knowledge_paths": ["/知识"], "channel": "fast", "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: 0.20
    s._call_llm_for_semantics = lambda *a, **k: None
    s.lung = None
    cid = "dlg:403-real"
    s._on_semantic_classify({"content": "刚才那轮回答完了吗？", "user_name": "小林",
                             "correlation_id": cid})
    p_sem = [x[1] for x in s.emits if x[0] == QICAEvent.CLASSIFY_RESULT][-1]
    assert p_sem["intent_type"] == "知识查询" and p_sem["confidence"] == 0.20
    assert p_sem["semantic_frame_digest"] and len(p_sem["semantic_frame_digest"]) <= 200
    assert p_sem["capability_plan_digest"] and len(p_sem["capability_plan_digest"]) <= 200
    # 2) Cortex 真实 _on_classify_result：视图摘要写 trace，旧字段/路由未变
    TR._pending.clear()
    c = PulseCortex.__new__(PulseCortex)
    c._pending_messages = {cid: {"content": "刚才那轮回答完了吗？", "user_name": "小林",
                                 "file_paths": [], "code_blocks": [], "m492_origin": "user"}}
    c._m345_dialog_ctx = {
        "dlg:403-prev": {"question": "上一轮真实问题", "user_name": "小林",
                         "method": "meta_cognitive_report", "ts": time.time()},
        cid: {"question": "刚才那轮回答完了吗？", "user_name": "小林",
              "method": "knowledge", "ts": time.time()}}
    c._dialog_output_done_set = {cid}
    # ★493.406 B2：旧断言依赖“当前问句当 last_turn”已按诚实缺口移除；先喂上一完成轮内存快照
    c._m49401_remember_last_turn({
        "correlation_id": "dlg:403-prev", "source": "cortex",
        "method": "meta_cognitive_report",
        "content": "上一轮真实完成答案（内存快照，供本轮对话态影子）"}, {})
    c._dialog_queue = deque(maxlen=10); c._pending_inner_world = {}
    c._m387_user_turn_open = {}; c._m345_lock = threading.Lock()
    c.logs = []; c.emits = []; c.routes = []
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    c._m487_dialog_trace = lambda *a, **k: None
    c._m426_keywords = lambda x: ["x"]
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload or {}))
    c._route_by_intent = lambda *a, **k: (c.routes.append(k) or {"status": "routed"})
    pl = dict(p_sem, correlation_id=cid, intent_type="知识查询",
              suggested_method="knowledge_retrieve", knowledge_paths=["/知识"],
              confidence=0.20, channel="fast")
    r_cls = c._on_classify_result(pl)
    assert r_cls["status"] == "routed" and len(c.routes) == 1
    # 3) InnerWorld 真实 _ir_run_detectors 旁路：trace 收到 arbitration；detector 链返回不改
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    for n in ("simple_query_local", "complaint_correction", "pure_emotion", "force_deep_think",
              "multi_step_task", "multi_branch_think", "branch_expand_request", "health_check",
              "deep_review_report", "meta_cognitive_report", "long_term_evolution", "rule_reason",
              "experience_route", "conflict_exclusive", "file_analysis", "code_call_chain",
              "simple_logic", "composite_logic", "symbolic_reason", "cognitive_operator"):
        setattr(iw, f"_detect_{n}", lambda ctx: None)
    ctx = SimpleNamespace(correlation_id=cid, question="刚才那轮回答完了吗？",
                          payload=dict(p_sem, question="刚才那轮回答完了吗？"),
                          _reasoning_start_time=time.time())
    # 不直接调 _m49401_arbitration_shadow、不注入候选：由真实 _ir_run_detectors 观测
    res = iw._ir_run_detectors(ctx)
    assert res is None
    TR.finish(cid)
    rows = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()]
    row = [x for x in rows if x.get("correlation_id") == cid][-1]
    assert row["semantic_frame_digest"] == p_sem["semantic_frame_digest"]
    assert row["capability_plan_digest"] == p_sem["capability_plan_digest"]
    assert isinstance(row.get("dialogue_state_digest"), dict)
    assert row["dialogue_state_digest"]["last_turn"]["question"] == "上一轮真实问题"
    assert isinstance(row.get("arbitration"), dict)
    arb = row["arbitration"]
    assert arb["shadow"] is True
    assert arb["would_handler"] == "dialogue_state_query" == arb["handled_by"]
    rej = " ".join(arb["rejected_candidates"])
    assert all(x in rej for x in ("simple_query_local", "force_deep_think", "simple_logic"))
    # 上游有值+旧字段完好
    assert row["intent_type"] == "知识查询" and row["intent"] == "知识"
    # 同链路正常相对时间输入不得标成 dialogue_state_query
    TR._pending.clear()
    for nq, ncid in (("刚才学了什么", "dlg:403-normal1"), ("昨天新增了什么", "dlg:403-normal2")):
        c._pending_messages[ncid] = {"content": nq, "user_name": "小林", "file_paths": [],
                                     "code_blocks": [], "m492_origin": "user"}
        c._m345_dialog_ctx[ncid] = {"question": nq, "user_name": "小林", "method": "knowledge",
                                    "ts": time.time()}
        s.emits.clear()
        s._on_semantic_classify({"content": nq, "user_name": "小林", "correlation_id": ncid})
        pn = [x[1] for x in s.emits if x[0] == QICAEvent.CLASSIFY_RESULT][-1]
        c._on_classify_result(dict(pn, correlation_id=ncid, intent_type="知识查询",
                                   suggested_method="knowledge_retrieve",
                                   knowledge_paths=["/知识"], confidence=0.2, channel="fast"))
        cn = SimpleNamespace(correlation_id=ncid, question=nq,
                             payload=dict(pn, question=nq),
                             _reasoning_start_time=time.time())
        iw._ir_run_detectors(cn)
        TR.finish(ncid)
        nrows = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()]
        nrow = [x for x in nrows if x.get("correlation_id") == ncid][-1]
        assert nrow["arbitration"]["would_handler"] != "dialogue_state_query", (nq, nrow["arbitration"])
        assert nrow["arbitration"]["handled_by"] != "dialogue_state_query", (nq, nrow["arbitration"])
    TR._pending.clear()


def _iw_with_detectors(winner=None, call_counter=None):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    names = ["simple_query_local", "complaint_correction", "pure_emotion", "force_deep_think",
             "multi_step_task", "multi_branch_think", "branch_expand_request", "health_check",
             "deep_review_report", "meta_cognitive_report", "long_term_evolution", "rule_reason",
             "experience_route", "conflict_exclusive", "file_analysis", "code_call_chain",
             "simple_logic", "composite_logic", "symbolic_reason", "cognitive_operator"]
    def _mk(nm):
        def _det(ctx):
            if call_counter is not None:
                call_counter[nm] = call_counter.get(nm, 0) + 1
            if winner == nm:
                return {"status": nm, "answer": "stub"}
            return None
        _det.__name__ = "_detect_" + nm
        return _det
    for nm in names:
        setattr(iw, "_detect_" + nm, _mk(nm))
    return iw


def test_t10_b1_real_detector_candidates_winner_all_none_and_call_counts(tmp_path, monkeypatch):
    import config
    from nucleus import dialogue_process_trace as TR
    from nucleus.request_arbitrator import remember_shadow, clear_shadow
    for flag in ("ENABLE_M49401_REQUEST_ARBITRATOR", "ENABLE_M49401_SEMANTIC_FRAME"):
        monkeypatch.setattr(config, flag, True, raising=False)
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    clear_shadow()
    # 1) 前序未命中 → 后序 force_deep_think 真命中（X 调用 1 次，之后不再调）
    calls = {}
    iw = _iw_with_detectors(winner="force_deep_think", call_counter=calls)
    cid = "dlg:b1-x"
    frame = SF.build_semantic_frame(raw_text="请深入分析推理逻辑缺陷", cid=cid,
                                    classification=_cls(), now=1.0)
    remember_shadow(cid, frame=frame, view={"last_turn": None})
    TR._pending.clear(); TR.begin(cid, "请深入分析推理逻辑缺陷", "小林")
    ctx = SimpleNamespace(correlation_id=cid, question="请深入分析推理逻辑缺陷",
                          payload={"semantic_frame": frame, "question": "请深入分析推理逻辑缺陷"},
                          _reasoning_start_time=time.time())
    r = iw._ir_run_detectors(ctx)
    assert r and r["status"] == "force_deep_think"
    assert calls.get("force_deep_think") == 1
    assert calls.get("simple_query_local") == 1 and calls.get("pure_emotion") == 1
    assert calls.get("multi_step_task", 0) == 0 and calls.get("simple_logic", 0) == 0
    TR.finish(cid)
    row = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()
           and json.loads(x).get("correlation_id") == cid][-1]
    arb = row["arbitration"]
    assert arb["would_handler"] == "force_deep_think" == arb["handled_by"]
    assert "simple_query_local" in arb["rejected_candidates"]
    assert "force_deep_think" not in arb["rejected_candidates"]
    # 2) 全不命中：明确 none，不是 knowledge_retrieve/分类方法名
    calls2 = {}
    iw2 = _iw_with_detectors(winner=None, call_counter=calls2)
    cid2 = "dlg:b1-none"
    TR._pending.clear(); TR.begin(cid2, "普通中性问题", "小林")
    f2 = SF.build_semantic_frame(raw_text="普通中性问题", cid=cid2, classification=_cls(), now=1.0)
    remember_shadow(cid2, frame=f2, view=None)
    ctx2 = SimpleNamespace(correlation_id=cid2, question="普通中性问题",
                           payload={"semantic_frame": f2}, _reasoning_start_time=time.time())
    assert iw2._ir_run_detectors(ctx2) is None
    TR.finish(cid2)
    row2 = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()
            and json.loads(x).get("correlation_id") == cid2][-1]
    arb2 = row2["arbitration"]
    assert arb2["would_handler"] == "none" and arb2["handled_by"] == "none"
    assert "knowledge_retrieve" not in (arb2["would_handler"], arb2["handled_by"])
    assert len(calls2) == 20  # 每个 detector 仅真实执行一次，无影子二次调用
    assert len(arb2["rejected_candidates"]) <= 8
    # 3) 关闭开关：同真实链不写 arbitration / 不改变返回值/调用次数
    monkeypatch.setattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR", False, raising=False)
    calls3 = {}
    iw3 = _iw_with_detectors(winner="force_deep_think", call_counter=calls3)
    TR._pending.clear(); cid3 = "dlg:b1-off"; TR.begin(cid3, "请深入分析推理逻辑缺陷", "小林")
    ctx3 = SimpleNamespace(correlation_id=cid3, question="请深入分析推理逻辑缺陷",
                           payload={"semantic_frame": f2}, _reasoning_start_time=time.time())
    r3 = iw3._ir_run_detectors(ctx3)
    TR.finish(cid3)
    assert r3 and r3["status"] == "force_deep_think"
    assert calls3.get("force_deep_think") == 1 and calls3.get("simple_query_local") == 1
    assert calls3.get("multi_step_task", 0) == 0
    row3 = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()
            and json.loads(x).get("correlation_id") == cid3][-1]
    assert "arbitration" not in row3
    clear_shadow()
