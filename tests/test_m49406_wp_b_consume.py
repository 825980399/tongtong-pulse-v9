# -*- coding: utf-8 -*-
import json
import threading
import time
from collections import deque
from types import SimpleNamespace

import pytest

import config
from nucleus import request_arbitrator as RA
from nucleus import dialogue_state_view as DV
from nucleus.qica.IntentChannels import ALL_INTENTS


def _flags(monkeypatch, consume=False, arbiter=False, pct=0, salt="m49401_consume", view=False):
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", consume, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR", arbiter, raising=False)
    monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_PCT", pct, raising=False)
    monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_SALT", salt, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_SEMANTIC_FRAME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_CAPABILITY_PLAN", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_DIALOGUE_STATE_VIEW", view, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_LEGS_LOG_QUERY", False, raising=False)


def _sem(local_intent="知识查询", local_method="knowledge_retrieve",
         local_paths=None, local_conf=0.20, llm=None):
    from organs.brain import PulseSemanticComprehension as PSM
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
    s._override_calls = []
    s._record_semantic_override = lambda *a, **k: s._override_calls.append((a, k))
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {
        "intent_type": local_intent, "suggested_method": local_method,
        "knowledge_paths": list(local_paths or ["/知识"]), "channel": "fast",
        "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: local_conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    class _Lung:
        model_name = "fake-model"
    s.lung = _Lung()
    return s, PSM


def _run_sem(s, PSM, q="分析一下推理逻辑缺陷", cid=None):
    s.emits.clear()
    r = s._on_semantic_classify({"content": q, "user_name": "小林",
                                 "correlation_id": cid or f"dlg:wb-{time.time_ns()}"})
    p = [x[1] for x in s.emits if "classify" in str(x[0]).lower()][-1]
    return r, p


def test_tw1_defaults_off_and_legacy_preserved(monkeypatch):
    # ★493.410：旧 legacy 覆写断言显式走 kill switch 回滚（默认已改为仅提案）
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    assert getattr(config, "ENABLE_M49401_SEMANTIC_FRAME") is False
    assert getattr(config, "ENABLE_M49401_DIALOGUE_STATE_VIEW") is False
    assert getattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR") is False
    assert getattr(config, "ENABLE_M49401_PROPOSAL_CONSUME") is False
    assert getattr(config, "ENABLE_M49401_CAPABILITY_PLAN") is False
    assert getattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST") is False
    assert getattr(config, "ENABLE_M49401_LEGS_LOG_QUERY") is False
    assert getattr(config, "M49401_PROPOSAL_CONSUME_PCT") == 0
    assert getattr(config, "M49401_PROPOSAL_CONSUME_SALT") == "m49401_consume"
    llm = {"intent": "概念解释", "confidence": 0.9, "method": "knowledge_retrieve",
           "paths": ["/知识"]}
    # consume关：legacy直接覆写照旧、无 proposal_consume_gate
    _flags(monkeypatch, consume=False, arbiter=False, pct=0)
    s, PSM = _sem(llm=llm); PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    r, p = _run_sem(s, PSM)
    assert p["intent_type"] == "概念解释" and p["confidence"] == 0.9
    assert p["suggested_method"] == "knowledge_retrieve" and p["knowledge_paths"] == ["/知识"]
    assert "proposal_consume_gate" not in p
    assert p["llm_applied"] is False and p["llm_reject_reason"] == "R0_shadow_only"
    # consume True 但仲裁器 False：gate=arbiter_off、不消费、旧覆写照旧
    _flags(monkeypatch, consume=True, arbiter=False, pct=100)
    s2, PSM = _sem(llm=llm); PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    r2, p2 = _run_sem(s2, PSM)
    assert p2["intent_type"] == "概念解释" and p2["confidence"] == 0.9
    assert p2["proposal_consume_gate"] == "arbiter_off"
    assert p2["llm_applied"] is False
    # PCT=0（开关开+仲裁器开）→ pct_miss + legacy仍覆写
    _flags(monkeypatch, consume=True, arbiter=True, pct=0)
    s3, PSM = _sem(llm=llm); PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    r3, p3 = _run_sem(s3, PSM)
    assert p3["intent_type"] == "概念解释" and p3["proposal_consume_gate"] == "pct_miss"


def test_tw2_consume_bucket_hit_pure_rules_and_same_source():
    assert RA.consume_bucket_hit("", 100, "s") is False
    assert RA.consume_bucket_hit("cid-1", 0, "s") is False
    assert RA.consume_bucket_hit("cid-1", -5, "s") is False
    assert RA.consume_bucket_hit("cid-1", "bad", "s") is False
    assert RA.consume_bucket_hit("cid-1", None, "s") is False
    assert RA.consume_bucket_hit("cid-1", 100, "s") is True
    assert RA.consume_bucket_hit("cid-1", 150, "s") is True
    assert RA.consume_bucket_hit("cid-1", 50, "s") == RA.consume_bucket_hit("cid-1", 50, "s")
    # salt 变化可分桶（找到至少一个不同的 cid）
    cids = [f"dlg:{i}" for i in range(500)]
    assert any(RA.consume_bucket_hit(c, 50, "saltA") != RA.consume_bucket_hit(c, 50, "saltB")
               for c in cids)
    # 25% 左右比例合理（数字稳定）
    hit = sum(1 for c in cids if RA.consume_bucket_hit(c, 25, "s"))
    assert 50 <= hit <= 190, hit
    import inspect
    from organs.brain import PulseSemanticComprehension as PSM
    from organs.brain import PulseInnerWorld as PIW
    assert "consume_bucket_hit" in inspect.getsource(PSM.PulseSemanticComprehension)
    assert "consume_bucket_hit" in inspect.getsource(PIW.PulseInnerWorld._ir_assemble_knowledge_answer)


def test_tw3_consume_applied_fields_and_payload(monkeypatch):
    _flags(monkeypatch, consume=True, arbiter=True, pct=100)
    llm = {"intent": "概念解释", "confidence": 0.9, "method": "cognitive_compute",
           "paths": ["/综合"]}
    s, PSM = _sem(llm=llm, local_intent="知识查询", local_conf=0.20); PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    r, p = _run_sem(s, PSM)
    assert p["intent_type"] == "概念解释"
    assert p["suggested_method"] == "cognitive_compute"
    assert p["knowledge_paths"] == ["/综合"]
    assert p["confidence"] == 0.9
    assert p["qica_intent_raw_before_llm"] == "知识查询"
    assert p["llm_proposal"]["applied"] is True and p["llm_proposal"]["reject_reason"] == ""
    assert p["llm_applied"] is True and p["llm_reject_reason"] == ""
    assert p["proposal_consume_gate"] == "applied"
    assert len(s._override_calls) == 1
    assert r["intent_type"] == "概念解释" and r["confidence"] == 0.9


def test_tw4_consume_reject_whole_rollback(monkeypatch):
    # ★493.410：PCT=0 legacy 覆写回滚断言显式走 kill switch（默认仅提案）
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    base_llm = {"intent": "概念解释", "confidence": 0.9, "method": "cognitive_compute",
                "paths": ["/综合"]}
    bad_cases = [
        ("paths_not_whitelisted", {**base_llm, "paths": ["/不存在"]}),
        ("paths_not_whitelisted", {**base_llm, "paths": ["/知识/" + "x" * 130]}),
        ("paths_not_whitelisted", {**base_llm, "paths": ["/综合", "/知识", "/技术", "/自我"]}),
        ("paths_not_whitelisted", {**base_llm, "paths": ["/知识//创新"]}),
        ("paths_not_whitelisted", {**base_llm, "paths": ["/知识/../自我"]}),
        ("method_not_in_enum", {**base_llm, "method": "garbage_method_xyz"}),
        ("intent_not_in_enum", {**base_llm, "intent": "未知意图XYZ"}),
    ]
    for why, llm in bad_cases:
        _flags(monkeypatch, consume=True, arbiter=True, pct=100)
        s, PSM = _sem(llm=llm, local_intent="知识查询", local_method="knowledge_retrieve",
                      local_paths=["/知识"], local_conf=0.20)
        PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
        r, p = _run_sem(s, PSM)
        assert p["intent_type"] == "知识查询", (why, p["intent_type"])
        assert p["suggested_method"] == "knowledge_retrieve", (why, p["suggested_method"])
        assert p["knowledge_paths"] == ["/知识"], (why, p["knowledge_paths"])
        assert p["confidence"] == 0.20, (why, p["confidence"])
        assert p["llm_applied"] is False
        assert p["llm_proposal"]["applied"] is False
        assert p["llm_reject_reason"] == why, (why, p["llm_reject_reason"])
        assert p["llm_proposal"]["reject_reason"] == why
        assert p["proposal_consume_gate"] == f"rejected:{why}"
        assert r["intent_type"] == "知识查询"
    # PCT=0 同输入（合法 LLM）→ legacy 覆写，证明开关真实控制
    _flags(monkeypatch, consume=True, arbiter=True, pct=0)
    llm_ok = {"intent": "概念解释", "confidence": 0.9, "method": "cognitive_compute",
              "paths": ["/综合"]}
    s0, PSM = _sem(llm=llm_ok, local_conf=0.20); PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    r0, p0 = _run_sem(s0, PSM)
    assert p0["suggested_method"] == "cognitive_compute" and p0["knowledge_paths"] == ["/综合"]
    assert p0["llm_applied"] is False and p0["proposal_consume_gate"] == "pct_miss"


def test_tw5_gate_and_constant_gates_not_bypassed(monkeypatch):
    _flags(monkeypatch, consume=True, arbiter=True, pct=100)
    # 1) same_intent
    llm_same = {"intent": "知识查询", "confidence": 0.9, "method": "knowledge_retrieve",
                "paths": ["/知识"]}
    s, PSM = _sem(llm=llm_same, local_intent="知识查询", local_conf=0.2)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    _, p = _run_sem(s, PSM)
    assert p["intent_type"] == "知识查询" and p["llm_applied"] is False
    assert p["proposal_consume_gate"] == "gate:same_intent"
    # 2) low conf / conf_gap
    _flags(monkeypatch, consume=True, arbiter=True, pct=100)
    llm_low = {"intent": "概念解释", "confidence": 0.40, "method": "cognitive_compute",
               "paths": ["/综合"]}
    s2, PSM = _sem(llm=llm_low, local_intent="知识查询", local_conf=0.50)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    _, p2 = _run_sem(s2, PSM)
    assert p2["intent_type"] == "知识查询" and p2["confidence"] == 0.50
    assert p2["llm_applied"] is False and p2["proposal_consume_gate"] == "gate:conf_gap"
    # 3) enum_invalid (empty LLM intent)
    _flags(monkeypatch, consume=True, arbiter=True, pct=100)
    llm_noi = {"intent": "", "confidence": 0.9, "method": "cognitive_compute",
               "paths": ["/综合"]}
    s3, PSM = _sem(llm=llm_noi, local_intent="知识查询", local_conf=0.2)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    _, p3 = _run_sem(s3, PSM)
    assert p3["intent_type"] == "知识查询" and p3["llm_applied"] is False
    assert p3["proposal_consume_gate"] == "gate:enum_invalid"
    # 4) llm_constant：预置同输出窗口（_M348_WIN 观测保留）
    _flags(monkeypatch, consume=True, arbiter=True, pct=100)
    llm_const = {"intent": "概念解释", "confidence": 0.9, "method": "cognitive_compute",
                 "paths": ["/综合"]}
    s4, PSM = _sem(llm=llm_const, local_intent="知识查询", local_conf=0.2)
    PSM._M348_WIN.clear(); PSM._M351_SAME_WIN.clear()
    PSM._M348_WIN.extend([("概念解释", 0.9), ("概念解释", 0.9)])
    _, p4 = _run_sem(s4, PSM)
    assert p4["intent_type"] == "知识查询" and p4["llm_applied"] is False
    assert p4["proposal_consume_gate"] == "gate:llm_constant"
    assert len(PSM._M348_WIN) >= 3  # A104 观测窗口仍记录，未被消费绕过


def _iw_for_paths(monkeypatch, pct=100):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._identity_lookup = lambda q: None
    iw._knowledge_retrieve = lambda q: None
    iw._is_answerable_value = lambda v: False
    iw._contemplative_reason = lambda q: None
    iw._inference_count = 0
    iw.seen_prefixes = []
    class _NodePool:
        def query(self, **kw):
            iw.seen_prefixes.append(kw.get("space_path_prefix"))
            return []
    iw.node_pool = _NodePool()
    _flags(monkeypatch, consume=True, arbiter=True, pct=pct)
    return iw


def test_tw6_path_local_normalize_only_when_bucket_hit(monkeypatch):
    iw = _iw_for_paths(monkeypatch, pct=100)
    sc = {"knowledge_paths": ["/推导/自主推导/"]}
    ctx = SimpleNamespace(question="推导题", correlation_id="cid:tw6", user_name="小林",
                          payload={"strategy_context": sc})
    iw._ir_assemble_knowledge_answer(ctx)
    assert iw.seen_prefixes == ["/推导/自主推导"]
    assert sc["knowledge_paths"] == ["/推导/自主推导/"]  # 原值未改
    # 桶未命中（PCT=0）→ 原样传尾斜杠
    iw2 = _iw_for_paths(monkeypatch, pct=0)
    sc2 = {"knowledge_paths": ["/推导/自主推导/"]}
    ctx2 = SimpleNamespace(question="推导题", correlation_id="cid:tw6", user_name="小林",
                           payload={"strategy_context": sc2})
    iw2._ir_assemble_knowledge_answer(ctx2)
    assert iw2.seen_prefixes == ["/推导/自主推导/"]
    # 桶命中但归一后非法（//）→ skip 不 query
    iw3 = _iw_for_paths(monkeypatch, pct=100)
    sc3 = {"knowledge_paths": ["/知识//创新"]}
    ctx3 = SimpleNamespace(question="知识题", correlation_id="cid:tw6", user_name="小林",
                           payload={"strategy_context": sc3})
    iw3._ir_assemble_knowledge_answer(ctx3)
    assert iw3.seen_prefixes == []
    assert sc3["knowledge_paths"] == ["/知识//创新"]
    # 开关关（PCT=100 但 consume off）→ 原样
    iw4 = _iw_for_paths(monkeypatch, pct=100)
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", False, raising=False)
    sc4 = {"knowledge_paths": ["/推导/自主推导/"]}
    ctx4 = SimpleNamespace(question="推导题", correlation_id="cid:tw6", user_name="小林",
                           payload={"strategy_context": sc4})
    iw4._ir_assemble_knowledge_answer(ctx4)
    assert iw4.seen_prefixes == ["/推导/自主推导/"]


def test_tw7_answer_source_full_mapping_and_view():
    asof = DV.answer_source_of
    assert asof("lung", "", True) == "external_correction"
    assert asof("lung", "", False) == "external_generation"
    for s in ("cortex", "cortex_watchdog", "cortex_offline_fallback",
              "cortex_risk_terminate", "crisis_referral", "visual_cortex", "cortex_fallback"):
        assert asof(s, "", False) == "local", s
    for m in ("direct_answer", "meta_dialog", "experience_replay",
              "contemplation_match", "safe_fallback",
              "self_report", "code_reasoning"):
        assert asof("inner_world", m, False) == "local", m
    for m in ("deep_think", "deep_contemplation", "contemplation",
              "contemplation_semantic", "self_awareness",
              "deep_self_review", "creative_solution", "ALL",
              "multi_branch_deep_think", "multi_step_execute"):
        assert asof("inner_world", m, False) == "external_generation", m
    assert asof("inner_world", "unknown_method_xyz", False) is None
    assert asof("some_unknown_source", "x", False) is None
    allowed = {"local", "external_correction", "external_generation", None}
    samples = [asof(s, m, r) for s in ("lung", "cortex", "inner_world", "weird")
               for m in ("direct_answer", "deep_think", "weird_method")
               for r in (True, False)]
    assert set(samples) <= allowed and "unknown" not in samples and "local_fallback" not in samples
    # 真 build_dialogue_state_view：lung+is_remediation True/False
    v1 = DV.build_dialogue_state_view(cid="c1", snapshot={
        "last_turn": {"question": "q", "answer_preview": "a", "method": "m",
                      "source": "lung", "is_remediation": True, "finished": True}})
    assert v1["last_turn"]["answer_source"] == "external_correction"
    v2 = DV.build_dialogue_state_view(cid="c2", snapshot={
        "last_turn": {"question": "q", "answer_preview": "a", "method": "m",
                      "source": "lung", "is_remediation": False, "finished": True}})
    assert v2["last_turn"]["answer_source"] == "external_generation"
    v3 = DV.build_dialogue_state_view(cid="c3", snapshot={
        "last_turn": {"question": "q", "answer_preview": "a",
                      "method": "deep_think", "source": "inner_world", "finished": True}})
    assert v3["last_turn"]["answer_source"] == "external_generation"


class _Info:
    def __init__(self): self.published = []
    def publish(self, p): self.published.append(p)


def _cortex_emit_ready():
    from organs.brain.PulseCortex import PulseCortex
    c = PulseCortex.__new__(PulseCortex)
    c.organ_name = "大脑皮层"; c.pulse_core = None; c.info_field = _Info()
    c._pulse_id_counter = 0
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: None
    c._m345_ledger_dialog = lambda *a, **k: None
    c._m345_lock = threading.Lock()
    c._m345_dialog_ctx = {}
    c._m387_user_turn_open = {}
    c._dialog_output_done_set = set()
    c._pending_inner_world = {}
    c._dialog_queue = deque(maxlen=10)
    c._pending_messages = {}
    c._intent_routes = {}
    c._route_by_intent = lambda *a, **k: {"status": "routed"}
    return c


def test_tw8_last_turn_real_emit_and_dlg6_shadow(tmp_path, monkeypatch):
    from nucleus.const import MouthEvent
    from nucleus import dialogue_process_trace as TR
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    from nucleus import semantic_frame_v2 as SF
    from nucleus.request_arbitrator import remember_shadow, clear_shadow
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    _flags(monkeypatch, consume=False, arbiter=True, pct=0, view=True)
    monkeypatch.setattr(config, "ENABLE_M49401_SEMANTIC_FRAME", True, raising=False)
    c = _cortex_emit_ready()
    c._m345_dialog_ctx["prev1"] = {"question": "上一轮问题", "user_name": "小林", "ts": time.time()}
    # 真 _emit：lung + is_remediation True / False 与 inner_world+method
    from organs.brain.PulseCortex import PulseCortex
    PulseCortex._emit(c, MouthEvent.SPEAK, {
        "correlation_id": "prev1", "content": "外答" * 80, "source": "lung",
        "method": "remote_model_generation", "is_remediation": True})
    lt = c._m49401_last_turn
    assert lt["question"] == "上一轮问题" and len(lt["answer_preview"]) <= 120
    assert lt["source"] == "lung" and lt["is_remediation"] is True and lt["finished"] is True
    assert lt["method"] == "remote_model_generation" and lt["cid"] == "prev1"
    from nucleus import dialogue_state_view as DV
    v = DV.build_dialogue_state_view(cid="prev1", cortex=c)
    assert v["last_turn"]["answer_source"] == "external_correction"
    assert v["last_turn"]["question"] == "上一轮问题"
    # 新 cid followup：视图必须取上一完成轮而非当前 ctx 问题
    c._m345_dialog_ctx["new-cid"] = {"question": "刚才那轮回答完了吗？", "user_name": "小林", "ts": time.time()}
    c._pending_messages["new-cid"] = {"content": "刚才那轮回答完了吗？", "user_name": "小林",
                                      "file_paths": [], "code_blocks": [], "m492_origin": "user"}
    TR._pending.clear()
    r = c._on_classify_result({"correlation_id": "new-cid", "channel": "fast",
                               "intent_type": "状态查询", "suggested_method": "knowledge_retrieve",
                               "knowledge_paths": ["/知识"], "confidence": 0.2})
    TR.finish("new-cid")
    rows = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()]
    row = [x for x in rows if x.get("correlation_id") == "new-cid"][-1]
    ds = row["dialogue_state_digest"]
    assert ds["last_turn"]["question"] == "上一轮问题", ds
    assert ds["last_turn"]["answer_source"] == "external_correction"
    assert "刚才那轮回答完了吗？" != ds["last_turn"]["question"]
    # 新 cid 走真实 _ir_run_detectors：frame 由 Semantic 风格构建并用 registry view 命中
    clear_shadow()
    frame = SF.build_semantic_frame(raw_text="刚才那轮回答完了吗？", cid="new-cid",
                                    classification={"intent_type": "状态查询",
                                                    "suggested_method": "knowledge_retrieve",
                                                    "knowledge_paths": ["/知识"],
                                                    "confidence": 0.2}, now=time.time())
    remember_shadow("new-cid", frame=frame, view=v)
    iw = PulseInnerWorld.__new__(PulseInnerWorld); iw._log = lambda *a, **k: None
    for nm in ("simple_query_local", "complaint_correction", "pure_emotion", "force_deep_think",
               "multi_step_task", "multi_branch_think", "branch_expand_request", "health_check",
               "deep_review_report", "meta_cognitive_report", "long_term_evolution", "rule_reason",
               "experience_route", "conflict_exclusive", "file_analysis", "code_call_chain",
               "simple_logic", "composite_logic", "symbolic_reason", "cognitive_operator"):
        setattr(iw, "_detect_" + nm, lambda ctx: None)
    TR._pending.clear(); TR.begin("new-cid", "刚才那轮回答完了吗？", "小林")
    ctx = SimpleNamespace(correlation_id="new-cid", question="刚才那轮回答完了吗？",
                          payload={"semantic_frame": frame}, _reasoning_start_time=time.time())
    assert iw._ir_run_detectors(ctx) is None
    TR.finish("new-cid")
    rows2 = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()]
    row2 = [x for x in rows2 if x.get("correlation_id") == "new-cid"][-1]
    assert row2["arbitration"]["would_handler"] == "dialogue_state_query" == row2["arbitration"]["handled_by"]
    # 无上一完成轮：last_turn=None 且不得假命中
    c_empty = _cortex_emit_ready()
    v_empty = DV.build_dialogue_state_view(cid="nohist", cortex=c_empty)
    assert v_empty["last_turn"] is None
    clear_shadow()
    f2 = SF.build_semantic_frame(raw_text="刚才那轮回答完了吗？", cid="nohist",
                                 classification={"intent_type": "状态查询",
                                                 "suggested_method": "knowledge_retrieve",
                                                 "knowledge_paths": ["/知识"], "confidence": 0.2},
                                 now=time.time())
    remember_shadow("nohist", frame=f2, view=v_empty)
    ctx2 = SimpleNamespace(correlation_id="nohist", question="刚才那轮回答完了吗？",
                           payload={"semantic_frame": f2}, _reasoning_start_time=time.time())
    TR._pending.clear(); TR.begin("nohist", "刚才那轮回答完了吗？", "小林")
    iw._ir_run_detectors(ctx2)
    TR.finish("nohist")
    rows3 = [json.loads(x) for x in open(TR.out_path(), encoding="utf-8") if x.strip()]
    row3 = [x for x in rows3 if x.get("correlation_id") == "nohist"][-1]
    assert row3["arbitration"]["would_handler"] != "dialogue_state_query"


def _lung_do_chat_fixture(reply, passed=True):
    from organs.body.PulseLung import PulseLung
    o = PulseLung.__new__(PulseLung)
    o.organ_name = "肺"; o.emits = []
    o._build_chat_prompt = lambda *a, **k: "chat prompt"
    o._call_ollama = lambda *a, **k: reply
    o._assess_remote_reply_quality = lambda r, q: {
        "passed": passed, "level": "high" if passed else "low",
        "score": 3 if passed else 1, "issues": []}
    o._feedback_quality_result = lambda **k: None
    o._emit = lambda et, payload=None, **kw: o.emits.append((et, dict(payload or {})))
    o._log = lambda *a, **k: None
    return o


def test_tw9_local_fallback_preserves_remediation_flag(monkeypatch):
    from nucleus.const import MouthEvent
    from organs.body.PulseLung import PulseLung
    # 1) 真调 _do_chat 三处 SPEAK 分支 × is_remediation True/False/省略
    scenarios = [
        ("passed", "这是一个真实长度超过二十字的中文本地模型回答内容，用于质量通过分支。", True),
        ("failed", "这是一个真实长度超过二十字的中文本地模型回答内容，用于质量不通过分支。", False),
        ("empty", "", True),
    ]
    for name, reply, passed in scenarios:
        for rem in (True, False, None):
            o = _lung_do_chat_fixture(reply, passed=passed)
            kw = {} if rem is None else {"is_remediation": rem}
            out = PulseLung._do_chat(o, "local-model", "测试问题", "小林", **kw)
            speaks = [p for et, p in o.emits if et == MouthEvent.SPEAK]
            assert len(speaks) == 1, (name, rem, speaks)
            assert speaks[0]["source"] == "lung"
            assert speaks[0]["is_remediation"] is bool(rem), (name, rem, speaks[0])
    # 2) 真调 _fallback_to_local：payload 标志透传 _do_chat kwargs
    for payload, expect in (
            ({"is_remediation": True, "correlation_id": "dlg:rem-406"}, True),
            ({"remediation_flag": True, "correlation_id": "dlg:rem-406"}, True),
            ({"correlation_id": "dlg:rem-406"}, False),
            ({"is_remediation": False, "remediation_flag": False}, False)):
        rw = PulseLung.__new__(PulseLung)
        rw._pick_local_model = lambda models, task: "local-model"
        rw._log = lambda *a, **k: None
        rw._call_success_count = 0; rw._call_fail_count = 0
        captured = {}
        def _fake_do_chat(*a, **k):
            captured["args"] = a; captured["kwargs"] = k
            return "真实本地回退答复内容足够长"
        rw._do_chat = _fake_do_chat
        res = PulseLung._fallback_to_local(
            rw, ["local-model"], "问题文本", "小林", payload, is_background=False)
        assert res and res.get("status") == "replied", res
        assert captured["kwargs"].get("is_remediation") is expect, (payload, captured)
        assert captured["kwargs"].get("correlation_id") == payload.get("correlation_id", "")
