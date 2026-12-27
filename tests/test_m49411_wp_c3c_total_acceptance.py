# -*- coding: utf-8 -*-
"""493.411 WP-C3C 终版总验收（493.401 补正三 §3.3，17 项 A1–E4）。"""
from __future__ import annotations

import inspect
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config
from nucleus import capability_plan as CP
from nucleus import dialogue_process_trace as TR
from nucleus import request_arbitrator as RA
from nucleus import semantic_frame_v2 as SF
from nucleus.autonomy import all_collab as AC
from nucleus.const import InferenceEvent, MouthEvent
from nucleus.knowledge.ingest_gate import should_ingest
from nucleus.qica.IntentChannels import ALL_INTENTS, INTENT_TO_METHOD
from nucleus.reasoning.SafeEvolutionExecutor import SafeEvolutionExecutor as SEE
from organs.body.PulseLiver import PulseLiver
from organs.body.PulseLung import PulseLung
from organs.body.PulseStomach import PulseStomach
from organs.brain import PulseAllAssistanceContract as C
from organs.brain import PulseSelfReport as PSR
from organs.brain import PulseSemanticComprehension as PSM
from organs.brain.PulseInnerWorld import PulseInnerWorld as IW


@pytest.fixture(autouse=True)
def _m49411_pin_old_evidence_fallback(monkeypatch):
    """★493.457：本文件 D1 断言旧版含“无真实检索结果”的兜底文案，显式固定证据整形开关关态。"""
    monkeypatch.setattr(config, "ENABLE_M49453_EVIDENCE_FORMAT_GUARD", False, raising=False)


def _step(cap, sid="s1", goal_id="g1", **over):
    s = {"step_id": sid, "goal_id": goal_id, "capability_id": cap,
         "read_only": True, "on_failure": "skip_step"}
    s.update(over)
    return s


def _mk_plan(steps, frame_id="sf_m49411"):
    return {"schema_version": CP.SCHEMA_VERSION, "plan_id": f"cp_{frame_id}",
            "frame_id": frame_id, "status": "shadow_ready", "steps": steps}


def _fake_inspector(issues):
    def _detect(target_organs=None, min_severity=None):
        return list(issues)
    return SimpleNamespace(detect_code_issues=_detect)


def _fake_pool(nodes):
    def _query(evol_level=None, space_path_prefix=None, limit=100, **kw):
        return list(nodes)
    return SimpleNamespace(query=_query)


def _fake_node_full():
    return SimpleNamespace(node_id="code-n1", space_path="/自我理解/代码/模块",
                           value="真实代码学习节点内容", timestamp=time.time() - 10)


def _fake_defects():
    return [{"file": "organs/brain/PulseSelfReport.py", "line": 42,
             "type": "hardcoded_template", "severity": "high",
             "description": "测试缺陷描述"}]


# ================================================================ A1-A3
def test_a1_learn_about_real_chain(tmp_path):
    lp = tmp_path / "legs_learn_log.json"
    lp.write_text(json.dumps([{
        "timestamp": time.time() - 60, "direction": "听", "source": "知识",
        "content_preview": "A1 真实最近学习内容"}], ensure_ascii=False),
        encoding="utf-8")
    plan = CP.build_shadow_plan({"frame_id": "sf_a1411", "goals": [
        {"goal_id": "g1", "goal_type": "learn_about", "statement": "最近学习"}]})
    caps = [s["capability_id"] for s in plan["steps"]]
    assert "local_knowledge_retrieve" in caps and "legs_learn_log" in caps
    providers = {
        "local_knowledge_retrieve": lambda: [{
            "id": "local:1", "source": "local_knowledge_retrieve",
            "path": "/知识/测试", "summary": "本地知识补充", "payload": {},
            "timestamp": 1.0}],
        "legs_learn_log": lambda: PSR.legs_learn_provider(
            days=30, limit=20, learn_log_path=str(lp)),
    }
    res = CP.execute_readonly_plan(plan, providers=providers, context={})
    assert res["status"] == "ok", res
    ans = PSR.build_self_report_answer("最近学习情况", res, days=30)
    assert "A1 真实最近学习内容" in ans
    legs_step = [s for s in res["steps"] if s["capability_id"] == "legs_learn_log"][0]
    assert legs_step["evidence"] and legs_step["evidence"][0]["path"] == str(lp)
    assert os.path.exists(legs_step["evidence"][0]["path"])


def test_a2_analyze_defect_real_chain():
    plan = CP.build_shadow_plan({"frame_id": "sf_a2411", "goals": [
        {"goal_id": "g1", "goal_type": "analyze_defect", "statement": "自审"}]})
    caps = [s["capability_id"] for s in plan["steps"]]
    assert "self_awareness" in caps and "code_learning_stats" in caps
    providers = {
        "self_awareness": lambda: PSR.self_awareness_provider(
            _fake_inspector(_fake_defects())),
        "code_learning_stats": lambda: PSR.code_learning_provider(
            _fake_pool([_fake_node_full()])),
    }
    res = CP.execute_readonly_plan(plan, providers=providers, context={})
    assert res["status"] == "ok", res
    ans = PSR.build_self_report_answer("自审缺陷", res, days=30)
    assert "二、推理/代码自审缺陷（SelfInspector medium+）" in ans
    assert "organs/brain/PulseSelfReport.py:42 [P0] hardcoded_template" in ans
    assert any(s["capability_id"] == "self_awareness" and s["evidence"]
               for s in res["steps"])
    assert res["evidence_ids"]


def test_a3_multi_goal_not_collapsed():
    plan = CP.build_shadow_plan({"frame_id": "sf_a3411", "goals": [
        {"goal_id": "g1", "goal_type": "learn_about", "statement": "学习"},
        {"goal_id": "g2", "goal_type": "analyze_defect", "statement": "自审"}]})
    steps = plan["steps"]
    assert len(steps) <= 4
    assert {s["goal_id"] for s in steps} == {"g1", "g2"}
    caps = {s["capability_id"] for s in steps}
    assert {"local_knowledge_retrieve", "legs_learn_log",
            "self_awareness", "code_learning_stats"} <= caps
    providers = {
        "local_knowledge_retrieve": lambda: [{"id": "local:1", "summary": "本地", "payload": {}}],
        "legs_learn_log": lambda: [{"id": "legs:1", "source": "legs_learn_log",
                                    "path": "/tmp/legs.json", "summary": "真实学习记录",
                                    "payload": {}, "timestamp": time.time()}],
        "self_awareness": lambda: PSR.self_awareness_provider(_fake_inspector(_fake_defects())),
        "code_learning_stats": lambda: PSR.code_learning_provider(_fake_pool([_fake_node_full()])),
    }
    res = CP.execute_readonly_plan(plan, providers=providers, context={})
    ans = PSR.build_self_report_answer("学习与自审", res, days=30)
    assert "一、最近学习情况（最近30天）" in ans
    assert "二、推理/代码自审缺陷（SelfInspector medium+）" in ans
    assert "真实学习记录" in ans and "organs/brain/PulseSelfReport.py:42" in ans


# ================================================================ B1-B3
def _mk_detector_iw():
    iw = IW.__new__(IW)
    iw._log = lambda *a, **k: None
    called = []
    iw._det_calls = called
    for _pr, _nm in RA.CURRENT_DETECTOR_CHAIN:
        def _mk(nm):
            def _d(ctx):
                called.append(nm)
                if nm in ("meta_cognitive_report", "force_deep_think"):
                    return {"status": nm, "answer": nm}
                return None
            return _d
        setattr(iw, "_detect_" + _nm, _mk(_nm))
    iw._m49401_arbitration_shadow = lambda *a, **k: None
    return iw


def test_b1_meta_beats_force_under_priority_adjust(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", True, raising=False)
    iw = _mk_detector_iw()
    ctx = SimpleNamespace(question="请做元认知自省", correlation_id="cid:b1",
                          payload={}, _reasoning_start_time=time.time())
    out = iw._ir_run_detectors(ctx)
    assert out and out["status"] == "meta_cognitive_report"
    assert "force_deep_think" not in iw._det_calls
    assert "meta_cognitive_report" in iw._det_calls
    frame = SF.build_semantic_frame(raw_text="元认知自省", cid="cid:b1",
                                    classification={"intent_type": "元认知报告",
                                                    "suggested_method": "meta_cognitive_report",
                                                    "knowledge_paths": ["/知识"], "confidence": 0.8},
                                    now=time.time())
    arb = RA.arbitrate_request(
        frame, None,
        detector_candidates=[{"name": "force_deep_think", "matched": True},
                             {"name": "meta_cognitive_report", "matched": True}],
        current_chain=RA.R3_2_DETECTOR_CHAIN)
    assert arb["would_handler"] == "meta_cognitive_report"
    assert arb["handled_by"] == "meta_cognitive_report"


def _mk_live_iw(node_pool=None, inspector=None):
    iw = IW.__new__(IW)
    iw._log = lambda *a, **k: None
    iw._inference_count = 0
    iw._inference_cache_lock = __import__("threading").RLock()
    iw._inference_cache = {}
    iw._cache_max = 100
    iw._knowledge_version = 1
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._emit = lambda *a, **k: None
    iw._m457_sample_write = lambda *a, **k: None
    iw._m269_lookup_experience = lambda q: None
    iw._ir_try_explicit_search = lambda ctx: None
    iw._ir_run_detectors = lambda ctx: (_ for _ in ()).throw(
        AssertionError("handler 命中后不得走 detector"))
    iw.node_pool = node_pool
    iw._self_inspector = inspector
    iw._fallback_calls = []
    iw._fallback_to_lung_model = lambda *a, **k: (
        iw._fallback_calls.append(1) or {"status": "inference_fallback_to_lung", "answer": None})
    return iw


def test_b2_priority_adjust_does_not_steal_code_reasoning(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M458_HANDLER_LIVE", True, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_SCOPE", "all", raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", 100, raising=False)
    monkeypatch.setattr(IW, "_M458_LIVE_WINDOW", [])
    monkeypatch.setattr(IW, "_M458_LIVE_TRIPPED", False)
    monkeypatch.setattr(IW, "_M458_LIVE_TRIP_REASON", "")
    iw = _mk_live_iw()
    ctx = SimpleNamespace(
        question="这个函数报错怎么修？", correlation_id="cid:b2", user_name="小林",
        payload={"strategy_context": {"qica_intent_type": "技术推理"}},
        _memory_context="报错在 config.py:12", _reasoning_start_time=time.time(),
        _question_complexity=0.3)
    out = iw._m456_request_core(ctx, {})
    assert out and out["status"] == "code_reasoning", out
    assert out["method"] == "code_reasoning"
    assert iw._m456_would_handler("技术推理", "这个函数报错怎么修？", 1)[0] == "code_reasoning"
    assert iw._fallback_calls == []


def test_b3_pct_zero_shadow_no_handled_by(tmp_path, monkeypatch):
    assert config.M49401_PROPOSAL_CONSUME_PCT == 0
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    TR._pending.clear()
    cid = "cid:b3:493411"
    TR.begin(cid, "你最近运行得怎么样", "小林")
    iw = _mk_live_iw()
    iw._m456_intent_shadow = IW._m456_intent_shadow.__get__(iw, IW)
    iw._m456_request_core = IW._m456_request_core.__get__(iw, IW)
    iw._m456_code_evidence_count = IW._m456_code_evidence_count.__get__(iw, IW)
    iw._m49407_priority_adjust_on = lambda: False
    iw._m456_intent_shadow_on = lambda: True
    iw._m457_sample_write = lambda *a, **k: None
    iw._ir_run_detectors = lambda ctx: {"status": "orig_chain", "answer": "旧链"}
    ctx = SimpleNamespace(
        question="你最近运行得怎么样", correlation_id=cid, user_name="小林",
        payload={"strategy_context": {"qica_intent_type": "元认知报告"}},
        _memory_context="", _reasoning_start_time=time.time(), _question_complexity=0.3)
    out = iw._m456_request_core(ctx, {})
    assert out and out["status"] == "orig_chain"
    row = TR.finish(cid, method="orig_chain", answer_preview="旧链")
    assert row is not None
    assert row.get("would_handler") == "self_report"
    assert row.get("handled_by") is None
    TR._pending.clear()


# ================================================================ C1-C3
def test_c1_method_enum_9_and_validation():
    enum = tuple(dict.fromkeys(v for v in INTENT_TO_METHOD.values() if isinstance(v, str)))
    assert len(enum) == 9 and len(PSM._r0_method_enum()) == 9
    local = {"intent": "知识查询", "method": "knowledge_retrieve",
             "paths": ["/知识"], "confidence": 0.2}
    valid_llm = {"intent": "概念解释", "confidence": 0.8,
                 "method": "knowledge_retrieve", "paths": ["/知识"]}
    p = C.build_semantic_proposal(correlation_id="cid:c1", local_value_before=local,
                                  llm_result=valid_llm)
    ok, _ = C.arbitrate_semantic_proposal(p, intent_enum=list(ALL_INTENTS), method_enum=list(enum))
    assert ok is True
    bad = dict(valid_llm, method="garbage_method_xyz")
    pb = C.build_semantic_proposal(correlation_id="cid:c1b", local_value_before=local,
                                   llm_result=bad)
    assert C.arbitrate_semantic_proposal(pb, intent_enum=list(ALL_INTENTS),
                                         method_enum=list(enum)) == (False, "method_not_in_enum")
    r0 = PSM._r0_build_shadow("cid:c1c", local, bad, intent_enum=list(ALL_INTENTS),
                              method_enum=list(enum))
    assert r0["llm_reject_reason"] == "method_not_in_enum"
    ps = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    ps._log = lambda *a, **k: None
    good_reply = json.dumps({"intent": "知识查询", "method": "knowledge_retrieve",
                             "paths": ["/知识"], "confidence": 0.5})
    bad_reply = json.dumps({"intent": "知识查询", "method": "garbage_method_xyz",
                            "paths": ["/知识"], "confidence": 0.5})
    assert ps._parse_llm_response(good_reply, "q") is not None
    assert ps._parse_llm_response(bad_reply, "q") is None


def test_c2_paths_single_source_whitelist():
    from nucleus.knowledge_paths import valid_path
    assert valid_path("/自我理解/代码") is True
    assert valid_path("/不存在路径") is False
    local = {"intent": "知识查询", "method": "knowledge_retrieve",
             "paths": ["/知识"], "confidence": 0.2}
    valid_llm = {"intent": "概念解释", "confidence": 0.8,
                 "method": "knowledge_retrieve", "paths": ["/自我理解/代码"]}
    enum = list(PSM._r0_method_enum())
    p = C.build_semantic_proposal(correlation_id="cid:c2", local_value_before=local,
                                  llm_result=valid_llm)
    assert C.arbitrate_semantic_proposal(p, intent_enum=list(ALL_INTENTS), method_enum=enum)[0] is True
    bad = dict(valid_llm, paths=["/不存在路径"])
    pb = C.build_semantic_proposal(correlation_id="cid:c2b", local_value_before=local,
                                   llm_result=bad)
    assert C.arbitrate_semantic_proposal(pb, intent_enum=list(ALL_INTENTS),
                                         method_enum=enum) == (False, "paths_not_whitelisted")
    ps = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    ps._log = lambda *a, **k: None
    ok_reply = json.dumps({"intent": "知识查询", "method": "knowledge_retrieve",
                           "paths": ["/自我理解/代码"], "confidence": 0.5})
    bad_reply = json.dumps({"intent": "知识查询", "method": "knowledge_retrieve",
                            "paths": ["/不存在路径"], "confidence": 0.5})
    assert ps._parse_llm_response(ok_reply, "q") is not None
    assert ps._parse_llm_response(bad_reply, "q") is None
    assert "knowledge_paths" in inspect.getsource(C)
    assert "knowledge_paths" in inspect.getsource(PSM.PulseSemanticComprehension)


def test_c3_alternating_intent_constant_gate(caplog):
    import logging
    intents = [x for x in ALL_INTENTS if x != "知识查询"][:3]
    assert len(intents) == 3 and len(set(intents)) == 3
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    with caplog.at_level(logging.WARNING):
        r1 = PSM.PulseSemanticComprehension._m337_override_allowed(
            "知识查询", 0.10, intents[0], 0.80, list(ALL_INTENTS))
        r2 = PSM.PulseSemanticComprehension._m337_override_allowed(
            "知识查询", 0.10, intents[1], 0.805, list(ALL_INTENTS))
        r3 = PSM.PulseSemanticComprehension._m337_override_allowed(
            "知识查询", 0.10, intents[2], 0.80, list(ALL_INTENTS))
    assert r3 == (False, "llm_constant"), (r1, r2, r3)
    assert any("[493.411][三闸]" in r.getMessage() and "交替常量" in r.getMessage()
               for r in caplog.records)
    # 置信跨度 >0.01 不误杀
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    r4 = PSM.PulseSemanticComprehension._m337_override_allowed(
        "知识查询", 0.10, intents[0], 0.80, list(ALL_INTENTS))
    r5 = PSM.PulseSemanticComprehension._m337_override_allowed(
        "知识查询", 0.10, intents[1], 0.90, list(ALL_INTENTS))
    r6 = PSM.PulseSemanticComprehension._m337_override_allowed(
        "知识查询", 0.10, intents[2], 0.85, list(ALL_INTENTS))
    assert r6[1] != "llm_constant", (r4, r5, r6)
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()


# ================================================================ D1-D4
def test_d1_deep_think_honest_fallback_no_banned():
    iw = IW.__new__(IW)
    iw.node_pool = None
    iw._log = lambda *a, **k: None
    iw._last_deep_think_partial = None
    iw._deep_think_total_budget = 40.0
    ans = iw._deep_think("没有本地证据的问题", max_rounds=3,
                         deadline=time.time() - 1)
    assert ans and "无真实检索结果" in ans
    for w in ("递进式", "广度思考", "前提追问", "最深层追问",
              "深层假设追问", "第一层", "第二层", "第三层"):
        assert w not in ans, w


def test_d2_scenario3_no_fake_verification():
    iw = IW.__new__(IW)
    iw._log = lambda *a, **k: None
    res = iw._attempt_practical_verification(
        "如果所有A都是B，那么这是逻辑推理吗",
        "这是关于逻辑推理的说明内容，长度足够进入验证。")
    assert res == {"status": "not_verifiable", "reason": "该类问题无真演算路径"}
    assert "event_type" not in res


def test_d3_capability_plan_precondition_gate():
    calls = []
    plan = _mk_plan([_step("legs_learn_log", preconditions=["memory_context", "user_ok"])])
    prov = {"legs_learn_log": lambda: calls.append(1) or [{"id": "e1"}]}
    res = CP.execute_readonly_plan(plan, providers=prov, context={"memory_context": "有"})
    assert calls == []
    assert res["steps"][0]["status"] == "precondition_failed"
    assert res["steps"][0]["gap"] == "precondition:user_ok"
    res2 = CP.execute_readonly_plan(
        plan, providers=prov, context={"memory_context": "有", "user_ok": True})
    assert calls == [1]
    assert res2["steps"][0]["status"] == "ok"


def test_d4_capability_plan_failure_truthful_gap():
    plan = _mk_plan([_step("legs_learn_log", on_failure="fallback_truthful_gap")])
    res = CP.execute_readonly_plan(
        plan, providers={"legs_learn_log": lambda: 1 / 0}, context={})
    assert res["steps"][0]["status"] == "truthful_gap"
    assert res["steps"][0]["gap"] == "provider_error:ZeroDivisionError"
    assert "provider_error:ZeroDivisionError" in res["truthful_gaps"]
    res2 = CP.execute_readonly_plan(plan, providers={}, context={})
    assert res2["steps"][0]["status"] == "truthful_gap"
    assert res2["steps"][0]["gap"] == "provider_missing"
    assert "provider_missing" in res2["truthful_gaps"]
    assert res["steps"][0]["evidence"] == []


# ================================================================ E1-E4
def test_e1_external_unverified_through_ingest_gate(monkeypatch):
    assert should_ingest("合法陈述内容", "", external_unverified=True) == (
        False, "EXTERNAL_UNVERIFIED")
    assert should_ingest("合法陈述内容", "", external_unverified=False) == (True, "OK")
    assert should_ingest("", "", external_unverified=True) == (False, "EMPTY")

    # 胃：开关 True 时带标记被拒且不落节点；False 时旧行为不因该标记拒绝
    st = PulseStomach.__new__(PulseStomach)
    st._log = lambda *a, **k: None
    st._m71_record_query_executed = lambda *a, **k: None
    st._extract_keywords = lambda c: (_ for _ in ()).throw(AssertionError("不应进入消化"))
    monkeypatch.setattr(config, "ENABLE_M49411_EXTERNAL_UNVERIFIED_GATE", True, raising=False)
    r = st._do_digest("合法陈述内容", "外部", "test", "C", {"emotion": "", "intensity": 0.0},
                      external_unverified=True)
    assert r == {"status": "rejected", "reason": "EXTERNAL_UNVERIFIED"}, r
    # 开关 False：should_ingest 不再收到 external_unverified=True
    monkeypatch.setattr(config, "ENABLE_M49411_EXTERNAL_UNVERIFIED_GATE", False, raising=False)
    import nucleus.knowledge.ingest_gate as IGmod
    cap311 = {}
    real_si = IGmod.should_ingest
    def _si_spy(text, source="", external_unverified=False):
        cap311["ext"] = external_unverified
        return False, "STOP_FOR_TEST"
    monkeypatch.setattr(IGmod, "should_ingest", _si_spy)
    r2 = st._do_digest("合法陈述内容", "外部", "test", "C", {"emotion": "", "intensity": 0.0},
                       external_unverified=True)
    assert r2["reason"] == "STOP_FOR_TEST"
    assert cap311.get("ext") is False
    monkeypatch.setattr(IGmod, "should_ingest", real_si)

    # 肝：payload external_unverified=True 被拒吸收；开关 False 恢复旧流程
    lv = PulseLiver.__new__(PulseLiver)
    lv._log = lambda *a, **k: None
    lv._m369_counts = {}
    a133_calls = []
    lv._a133_should_ingest = lambda payload, content: (
        a133_calls.append(1) or {"action": "reject", "canonical": "x", "external": False,
                                 "reason": "stub"})
    monkeypatch.setattr(config, "ENABLE_M49411_EXTERNAL_UNVERIFIED_GATE", True, raising=False)
    lv._on_digest_knowledge({"content": "合法陈述内容测试E1", "source_organ": "外部",
                             "external_unverified": True})
    assert a133_calls == []
    monkeypatch.setattr(config, "ENABLE_M49411_EXTERNAL_UNVERIFIED_GATE", False, raising=False)
    lv._on_digest_knowledge({"content": "合法陈述内容测试E1", "source_organ": "外部",
                             "external_unverified": True})
    assert len(a133_calls) == 1
    # CapabilityPlan evidence external_unverified 贯穿仍 True
    plan = _mk_plan([_step("legs_learn_log")])
    res = CP.execute_readonly_plan(
        plan, providers={"legs_learn_log": lambda: [{"id": "ext", "external_unverified": True}]},
        context={})
    assert res["steps"][0]["external_unverified"] is True
    assert res["external_unverified"] is True


def test_e2_479_shadow_no_pick_and_ledger_isolation(tmp_path, monkeypatch):
    assert config.ENABLE_M479_ALL_COLLAB_PICK is False
    # shadow_target_gate 原因矩阵
    assert AC.shadow_target_gate("bad", "x=1") == (False, "invalid_issue")
    assert AC.shadow_target_gate({}, "x=1") == (False, "missing_method")
    assert AC.shadow_target_gate({"method": "f"}, " ") == (False, "empty_code_snippet")
    assert AC.shadow_target_gate({"method": "f", "file": "a.txt"}, "def f():\n pass") == (
        False, "non_python_target")
    assert AC.shadow_target_gate({"method": "f", "file": "tests/test_a.py"},
                                 "def f():\n pass") == (False, "test_target")
    assert AC.shadow_target_gate({"method": "f", "file": "a_test.py"},
                                 "def f():\n pass") == (False, "test_target")
    assert AC.shadow_target_gate({"method": "f", "file": "organs/a.py"},
                                 "def f():\n pass") == (True, "")
    assert AC.shadow_target_gate({"method": "f"}, "def f():\n pass") == (True, "")

    # 测试文件/非 .py 目标被 guard 跳过，不调 generate_candidates / note_round
    counter = {"gc": 0, "nr": 0}
    with monkeypatch.context() as _mp:
        _mp.setattr(AC, "generate_candidates",
                    lambda *a, **k: counter.__setitem__("gc", counter["gc"] + 1) or {})
        _mp.setattr(AC, "note_round",
                    lambda *a, **k: counter.__setitem__("nr", counter["nr"] + 1) or {})
        see = SEE.__new__(SEE)
        a = see._m479_all_collab("p", "原答案", {"method": "f", "file": "tests/test_x.py"},
                                 "def f():\n    return 1")
        b = see._m479_all_collab("p", "原答案", {"method": "f", "file": "a.txt"},
                                 "def f():\n    return 1")
    assert a == "原答案" and b == "原答案"
    assert counter == {"gc": 0, "nr": 0}

    # 生产台账不被触碰
    p_prod1 = os.path.join(ROOT, "data", "autonomy", "all_collab.jsonl")
    p_prod2 = os.path.join(ROOT, "data", "patches", "approval_trace.jsonl")
    def _snap(p):
        if not os.path.exists(p):
            return None
        st = os.stat(p)
        return (st.st_size, st.st_mtime_ns, open(p, "rb").read())
    snap1, snap2 = _snap(p_prod1), _snap(p_prod2)

    # 默认 PICK=False：候选 100 分完整方法仍原答案；临时台账 picked=False/shadow_keep/external_unverified
    monkeypatch.setattr(config, "ENABLE_M479_ALL_COLLAB", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M479_ALL_COLLAB_PICK", False, raising=False)
    monkeypatch.setattr(config, "M479_ALL_COLLAB_ASYNC_SHADOW", False, raising=False)
    monkeypatch.setattr(config, "M479_ALL_COLLAB_TRIGGER_BELOW", 85, raising=False)
    ledger = tmp_path / "all_collab.jsonl"
    monkeypatch.setattr(AC, "_ledger_path", lambda: str(ledger))
    full = "def f(self):\n    return 2\n"
    fake = {"ok": True, "elapsed": 0.1, "usable": 1,
            "candidates": [{"channel": "c1", "model": "m1", "ok": True, "score": 100,
                            "code": full, "elapsed": 0.1, "error": None,
                            "score_detail": {"score": 100, "full_method": True,
                                             "behavior_verified": True}}],
            "best": {"channel": "c1", "model": "m1", "score": 100, "code": full,
                     "score_detail": {"score": 100, "full_method": True,
                                      "behavior_verified": True}}}
    monkeypatch.setattr(AC, "generate_candidates", lambda *a, **k: fake)
    bad = "def f(:\n    pass"
    out = see._m479_all_collab("p", bad, {"method": "f", "file": "organs/a.py"}, full)
    assert out == bad
    rows = [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert rows and rows[-1]["picked"] is False
    assert rows[-1]["picked_reason"] == "shadow_keep"
    assert rows[-1]["external_unverified"] is True
    assert _snap(p_prod1) == snap1 and _snap(p_prod2) == snap2


def test_e3_handler_evidence(tmp_path, monkeypatch):
    assert config.ENABLE_LEGACY_INTEGRATE_ANSWERS is False
    lung = PulseLung.__new__(PulseLung)
    lung._log = lambda *a, **k: None
    orig = "本地原始答案内容" * 4
    reply = "完全无关的大模型回复" * 4
    assert lung._integrate_answers(orig, reply, "prompt") == orig
    assert lung._integrate_answers(orig, reply, "prompt") != reply

    # 真实 self_report handler 链：fallback 哨兵 0 次、无 inference_fallback_to_lung、证据路径真实
    monkeypatch.setattr(config, "ENABLE_M458_HANDLER_LIVE", True, raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_SCOPE", "all", raising=False)
    monkeypatch.setattr(config, "M458_HANDLER_LIVE_PCT", 100, raising=False)
    monkeypatch.setattr(IW, "_M458_LIVE_WINDOW", [])
    monkeypatch.setattr(IW, "_M458_LIVE_TRIPPED", False)
    monkeypatch.setattr(IW, "_M458_LIVE_TRIP_REASON", "")
    lp = tmp_path / "l.json"
    lp.write_text(json.dumps([{
        "timestamp": time.time() - 30, "direction": "听", "source": "知识",
        "content_preview": "E3 临时双腿学习记录"}], ensure_ascii=False), encoding="utf-8")
    orig_legs = PSR.legs_learn_provider
    monkeypatch.setattr(PSR, "legs_learn_provider",
                        lambda days=30, limit=20, learn_log_path=None:
                        orig_legs(days=days, limit=limit, learn_log_path=str(lp)))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    TR._pending.clear()
    cid = "cid:e3:self"
    TR.begin(cid, "你最近运行得怎么样", "小林")
    iw = _mk_live_iw(
        node_pool=_fake_pool([]),
        inspector=_fake_inspector([]))
    iw._emit = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._m456_intent_shadow = lambda ctx: {}
    iw._m49408_handler_live_try = IW._m49408_handler_live_try.__get__(iw, IW)
    iw._get_self_inspector = lambda: iw._self_inspector
    ctx = SimpleNamespace(
        question="你最近运行得怎么样", correlation_id=cid, user_name="小林",
        payload={"strategy_context": {"qica_intent_type": "元认知报告"}},
        _memory_context="", _reasoning_start_time=time.time(), _question_complexity=0.3)
    out = iw._m49408_handler_live_try(ctx)
    assert out and out["status"] == "self_report", out
    assert iw._fallback_calls == []
    assert "inference_fallback_to_lung" not in out
    ev_list = out.get("final_answer_evidence_list") or []
    assert ev_list
    legit_paths = []
    for item in ev_list:
        parts = str(item).split("|")
        if len(parts) >= 3 and parts[2] not in ("-", ""):
            legit_paths.append(parts[2])
    assert any(os.path.exists(p) for p in legit_paths if p.startswith(str(tmp_path)))
    row = TR.finish(cid, method=out["method"], answer_preview=out["answer"],
                    **{k: out[k] for k in ("final_answer_source",
                                           "final_answer_evidence_list",
                                           "applied_proposals", "external_unverified")})
    assert row and row["would_handler"] == "self_report"
    assert row["handled_by"] == "self_report"
    assert row["final_answer_source"] == "local"
    TR._pending.clear()

    # code_reasoning 证据清单含真实源码路径并可 os.path.exists
    iw2 = _mk_live_iw()
    iw2._m456_intent_shadow = lambda ctx: {}
    iw2._m49408_handler_live_try = IW._m49408_handler_live_try.__get__(iw2, IW)
    ctx2 = SimpleNamespace(
        question="这个函数报错怎么修", correlation_id="cid:e3:code", user_name="小林",
        payload={"strategy_context": {"qica_intent_type": "技术推理"}},
        _memory_context="报错在 organs/brain/PulseInnerWorld.py:1",
        _reasoning_start_time=time.time(), _question_complexity=0.3)
    out2 = iw2._m49408_handler_live_try(ctx2)
    assert out2 and out2["status"] == "code_reasoning", out2
    evs2 = out2.get("final_answer_evidence_list") or []
    assert any("code_evidence|organs/brain/PulseInnerWorld.py:1" == x for x in evs2)
    assert os.path.exists(os.path.join(ROOT, "organs", "brain", "PulseInnerWorld.py"))
    assert iw2._fallback_calls == []


def test_e4_external_unverified_three_places_and_trace(tmp_path, monkeypatch):
    # ① CapabilityPlan 外部证据透传
    plan = _mk_plan([_step("legs_learn_log")])
    res = CP.execute_readonly_plan(
        plan,
        providers={"legs_learn_log": lambda: [{"id": "ext1", "external_unverified": True}]},
        context={})
    assert res["steps"][0]["external_unverified"] is True
    assert res["external_unverified"] is True

    # ② trace：llm_applied=True → external_correction/external_unverified/applied_proposals
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    TR._pending.clear()
    local = {"intent": "知识查询", "method": "knowledge_retrieve",
             "paths": ["/知识"], "confidence": 0.2}
    prop = C.build_semantic_proposal(
        correlation_id="cid:e4", local_value_before=local,
        llm_result={"intent": "概念解释", "confidence": 0.8,
                    "method": "knowledge_retrieve", "paths": ["/知识"]})
    assert isinstance(prop, dict)
    TR.begin("cid:e4:applied", "语义应用", "小林")
    TR.stamp("cid:e4:applied", llm_applied=True, llm_proposal=prop,
             final_answer_evidence_list=["ev:1|local|/知识|1.0"])
    row_a = TR.finish("cid:e4:applied", method="knowledge_retrieve", answer_preview="答案")
    assert row_a["external_unverified"] is True
    assert row_a["final_answer_source"] == "external_correction"
    assert row_a["applied_proposals"]
    assert row_a["final_answer_evidence_list"] == ["ev:1|local|/知识|1.0"]

    TR.begin("cid:e4:shadow", "仅影子提案", "小林")
    TR.stamp("cid:e4:shadow", llm_applied=False, llm_proposal=prop)
    row_s = TR.finish("cid:e4:shadow", method="knowledge_retrieve", answer_preview="答案")
    assert row_s["external_unverified"] is False
    assert row_s["final_answer_source"] == "local"
    assert row_s["applied_proposals"] == []

    # 显式优先 / 不派生 external_generation / 开关 False → None
    ff = TR.build_final_answer_fields(
        payload={"final_answer_source": "local", "external_unverified": True,
                 "final_answer_evidence_list": ["a|b"]},
        ctx={"final_answer_source": "external_generation"},
        record={"final_answer_source": "external_correction"})
    assert ff["final_answer_source"] == "local"
    assert ff["final_answer_evidence_list"] == ["a|b"]
    assert ff["external_unverified"] is True
    ff2 = TR.build_final_answer_fields(payload={"llm_applied": True})
    assert ff2["final_answer_source"] == "external_correction"
    assert ff2["final_answer_source"] != "external_generation"
    monkeypatch.setattr(config, "ENABLE_M49411_TRACE_FINAL_FIELDS", False, raising=False)
    TR.begin("cid:e4:off", "开关关", "小林")
    TR.stamp("cid:e4:off", llm_applied=True, llm_proposal=prop)
    row_off = TR.finish("cid:e4:off", method="knowledge_retrieve", answer_preview="答案")
    assert row_off["final_answer_source"] is None
    assert row_off["final_answer_evidence_list"] is None
    assert row_off["applied_proposals"] is None
    assert row_off["external_unverified"] is None
    TR._pending.clear()

    # ③ 479 临时台账每行 external_unverified is True 且不改调用方 dict
    ledger = tmp_path / "ledger_e4.jsonl"
    orig_rec = {"schema": "479.all_collab.v1", "picked": False}
    AC.note_round(orig_rec, ledger_path=str(ledger))
    AC.note_round({"schema": "479.all_collab.v1", "picked": False}, ledger_path=str(ledger))
    assert "external_unverified" not in orig_rec
    rows = [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(rows) == 2 and all(r.get("external_unverified") is True for r in rows)
