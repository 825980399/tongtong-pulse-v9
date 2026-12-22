# -*- coding: utf-8 -*-
import json, os, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

EXPECTED = {
    "身份确认": "身份", "情感表达": "身份", "情感问候": "身份", "自我查询": "身份",
    "关系查询": "关系",
    "知识查询": "知识", "概念解释": "知识", "规则查阅": "知识", "一般对话": "知识",
    "记忆回想": "知识", "搜索获取": "知识", "追问澄清": "知识", "否定质疑": "知识",
    "技术推理": "代码",
    "系统命令": "状态", "状态查询": "状态", "健康检查": "状态", "元认知报告": "状态",
    "学习成长": "状态", "时间日程": "状态",
    "创造性思考": "创作",
    "任务执行": "规划", "请求帮助": "规划", "子代理任务": "规划",
    "深度分析": "分析", "对比分析": "分析",
}


def _cortex():
    from organs.brain.PulseCortex import PulseCortex
    return PulseCortex.__new__(PulseCortex)


def test_t1_mapping_all_26_and_distribution():
    from nucleus.qica.IntentChannels import ALL_INTENTS
    from config import INTENT_ROUTES
    c = _cortex()
    assert set(ALL_INTENTS) == set(EXPECTED) and len(ALL_INTENTS) == 26
    got = {}
    for it in ALL_INTENTS:
        d = c._map_qica_result_to_intent_detail(it, "fast")
        assert d["semantic_mapping_version"] == "v1_20261219"
        assert d["qica_intent_raw"] == it and d["qica_intent_mapped"] == EXPECTED[it], (it, d)
        assert d["mapping_fallback"] is False
        assert d["qica_intent_mapped"] in INTENT_ROUTES
        assert c._map_qica_result_to_intent(it, "fast") == EXPECTED[it]
        got[it] = d["qica_intent_mapped"]
    dist = {}
    for v in got.values():
        dist[v] = dist.get(v, 0) + 1
    assert dist == {"身份": 4, "关系": 1, "知识": 8, "代码": 1, "状态": 6,
                    "创作": 1, "规划": 3, "分析": 2}, dist
    assert got["创造性思考"] == "创作" and got["规则查阅"] == "知识"


def test_t2_unknown_intent_fallback_knowledge():
    c = _cortex()
    d = c._map_qica_result_to_intent_detail("未知新意图_XYZ", "fast")
    assert d["qica_intent_mapped"] == "知识" and d["mapping_fallback"] is True
    assert d["qica_intent_raw"] == "未知新意图_XYZ"
    assert c._map_qica_result_to_intent("未知新意图_XYZ", "fast") == "知识"
    assert c._map_qica_result_to_intent(None, "fast") == "知识"
    d2 = c._map_qica_result_to_intent_detail(None, "fast")
    assert d2["mapping_fallback"] is True and d2["qica_intent_mapped"] == "知识"


def _sem():
    from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension
    s = PulseSemanticComprehension.__new__(PulseSemanticComprehension)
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
    from nucleus.qica.IntentChannels import ALL_INTENTS
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    return s


def _run_sem(s, *, local_intent="知识查询", local_conf=0.9, llm=None):
    s._local_classify = lambda *a, **k: {
        "intent_type": local_intent, "suggested_method": "knowledge_retrieve",
        "knowledge_paths": ["/知识"], "channel": "fast", "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: local_conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    s.emits.clear()
    r = s._on_semantic_classify({"content": "光合作用是什么", "user_name": "小林",
                                 "correlation_id": f"cid-{time.time_ns()}"})
    p = [x[1] for x in s.emits if x[0] == "qica.classify_result" or "classify" in str(x[0]).lower()]
    if not p:
        p = [x[1] for x in s.emits]
    return r, p[-1]


import time


def test_t3_shadow_reject_rules_and_payload_unchanged(monkeypatch):
    # ★493.410：旧覆写行为由 kill switch 显式回滚（默认已改为仅提案）
    import config as _cfg410
    monkeypatch.setattr(_cfg410, "ENABLE_LLM_OVERRIDE_PROPOSAL", False, raising=False)
    # 1) 低置信 + 未调用 LLM（need_llm False? 高阈值 makes need_llm True but fake None -> no_llm_result）
    s = _sem(); r, p = _run_sem(s, local_intent="知识查询", local_conf=0.20, llm=None)
    assert p["reject_shadow"] is True
    assert p["reject_reasons"] == ["low_conf", "llm_no_valid_support"], p
    assert p["intent_type"] == "知识查询" and p["suggested_method"] == "knowledge_retrieve"
    assert p["knowledge_paths"] == ["/知识"] and p["confidence"] == 0.20
    assert p["llm_gate_reason"] == "no_llm_result" and p["llm_shadow_intent"] == ""
    assert "拒绝" not in str(p) and "拦截" not in str(p)
    # 2) 高置信有效意图 → 无拒识，原字段不变
    s2 = _sem(); r2, p2 = _run_sem(s2, local_intent="概念解释", local_conf=0.90, llm=None)
    assert p2["reject_shadow"] is False and p2["reject_reasons"] == []
    assert p2["intent_type"] == "概念解释" and p2["confidence"] == 0.90
    assert p2["llm_gate_reason"] == "not_called" and p2["llm_shadow_intent"] == ""
    # 3) out-of-enum 高置信
    s3 = _sem(); r3, p3 = _run_sem(s3, local_intent="不存在意图", local_conf=0.95, llm=None)
    assert p3["reject_shadow"] is True and p3["reject_reasons"] == ["out_of_enum"]
    assert p3["intent_type"] == "不存在意图" and p3["confidence"] == 0.95
    # 4) 低置信但 LLM 有效支持（ok）→ 仅 low_conf，不附加 llm_no_valid_support
    llm_ok = {"intent": "概念解释", "confidence": 0.92, "method": "knowledge_retrieve",
              "paths": ["/知识"]}
    s4 = _sem(); r4, p4 = _run_sem(s4, local_intent="知识查询", local_conf=0.20, llm=llm_ok)
    # LLM 有效支持后最终 confidence=0.92，低置信已解除 → 无拒识
    assert p4["reject_reasons"] == [], p4
    assert p4["reject_shadow"] is False
    assert p4["llm_gate_reason"] == "ok" and p4["llm_shadow_intent"] == "概念解释"
    assert p4["intent_type"] == "概念解释" and p4["confidence"] == 0.92
    # 5) LLM 返回枚举外意图 → enum_invalid，本地不变且加 llm_no_valid_support
    llm_bad = {"intent": "枚举外LLM", "confidence": 0.99, "method": "x", "paths": ["/x"]}
    s5 = _sem(); r5, p5 = _run_sem(s5, local_intent="知识查询", local_conf=0.20, llm=llm_bad)
    assert p5["reject_reasons"] == ["low_conf", "llm_no_valid_support"], p5
    assert p5["llm_gate_reason"] == "enum_invalid" and p5["llm_shadow_intent"] == "枚举外LLM"
    assert p5["intent_type"] == "知识查询" and p5["confidence"] == 0.20
    # 6) 直接 helper 边界
    from organs.brain.PulseSemanticComprehension import evaluate_reject_shadow
    assert evaluate_reject_shadow("", 0.1, False, "not_called")["reject_reasons"] == [
        "low_conf", "out_of_enum", "llm_no_valid_support"]
    assert evaluate_reject_shadow("知识查询", 0.5, False, "not_called")["reject_shadow"] is False


def test_t3_self_eval_blocked_reason_preserved():
    s = _sem()
    s._m355_is_self_eval = lambda c: True
    r, p = _run_sem(s, local_intent="知识查询", local_conf=0.20, llm={"intent": "概念解释", "confidence": 0.9})
    assert p["llm_gate_reason"] == "self_eval_blocked"
    assert p["reject_reasons"] == ["low_conf", "llm_no_valid_support"]
    assert p["intent_type"] == "知识查询" and p["confidence"] == 0.20


def _ctx_row(cid, *, intent_type="知识查询", suggested="knowledge_retrieve",
             local_route=None, payload_extra=None):
    from organs.brain.PulseCortex import PulseCortex
    c = PulseCortex.__new__(PulseCortex)
    c._pending_messages = {cid: {"content": "测试问题", "user_name": "小林",
                                 "file_paths": [], "code_blocks": [], "m492_origin": "user"}}
    c.logs = []; c.route_calls = []; c.emits = []
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: c.logs.append(str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c._m426_keywords = lambda x: ["测试", "问题"]
    c._emit = lambda et, payload=None, **k: c.emits.append((et, payload or {}))
    c._route_by_intent = lambda *a, **k: (c.route_calls.append(k) or {"status": "routed"})
    c._m4939_organ_route = lambda payload, content, cls: local_route
    return c


def test_t4_trace_10_fields_and_self_index_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    import config
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4939_OFFLINE_LOCAL", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4939_ORGAN_ROUTE", True, raising=False)
    from nucleus.self_index import offline_local as OL
    monkeypatch.setattr(OL, "offline_active", lambda: True)
    from nucleus import dialogue_process_trace as trace
    trace._pending.clear()
    payload = {"intent_type": "知识查询", "suggested_method": "self_index",
               "knowledge_paths": ["/知识"], "confidence": 0.9, "llm_used": False,
               "llm_gate_reason": "not_called", "llm_shadow_intent": "",
               "reject_shadow": False, "reject_reasons": [],
               "correlation_id": "cidX", "channel": "fast"}
    def run(cid, route, intent_type="知识查询", suggested="knowledge_retrieve"):
        c = _ctx_row(cid, intent_type=intent_type, suggested=suggested, local_route=route)
        pl = dict(payload, correlation_id=cid, intent_type=intent_type, suggested_method=suggested)
        r = c._on_classify_result(pl)
        trace.finish(cid, answer_preview="ok")
        crit = trace.out_path()
        rows = [json.loads(x) for x in open(crit, encoding="utf-8") if x.strip()]
        row = [x for x in rows if x.get("correlation_id") == cid][-1]
        return c, r, row
    # local branch (early return before route)
    c1, r1, row1 = run("cid-local", {"status": "self_index_local", "content": "本地答案",
                                     "reasoning_path": "self_index", "organ": "眼睛"})
    assert r1["status"] == "self_index_local" and c1.route_calls == []
    assert row1["self_index_path"] == "cortex_4939_local"
    # clarify branch
    c2, r2, row2 = run("cid-clar", {"status": "self_index_clarify", "content": "是哪个？",
                                    "reasoning_path": "self_index_clarify"}, intent_type="自我查询")
    assert r2["status"] == "self_index_clarify" and c2.route_calls == []
    assert row2["self_index_path"] == "cortex_4939_clarify"
    # piw_default: route None + 自我查询/self_index
    c3, r3, row3 = run("cid-piw", None, intent_type="自我查询", suggested="self_index")
    assert r3["status"] == "routed" and len(c3.route_calls) == 1
    assert row3["self_index_path"] == "piw_default"
    # normal: route None + 普通意图 → ""
    c4, r4, row4 = run("cid-norm", None, intent_type="创造性思考", suggested="knowledge_retrieve")
    assert r4["status"] == "routed" and row4["self_index_path"] == ""
    assert row4["qica_intent_raw"] == "创造性思考" and row4["qica_intent_mapped"] == "创作"
    assert row4["mapping_fallback"] is False
    # 10 fields present & values
    for row in (row1, row2, row3, row4):
        for k in ("semantic_mapping_version", "qica_intent_raw", "qica_intent_mapped",
                  "mapping_fallback", "reject_shadow", "reject_reasons", "llm_used",
                  "llm_gate_reason", "llm_shadow_intent", "self_index_path"):
            assert k in row, (k, row)
        assert row["semantic_mapping_version"] == "v1_20261219"
        assert row["reject_reasons"] == [] and row["llm_gate_reason"] == "not_called"
        assert row["llm_used"] is False and row["llm_shadow_intent"] == ""
    # unknown intent fallback trace
    c5, r5, row5 = run("cid-unk", None, intent_type="未知意图ABC", suggested="knowledge_retrieve")
    assert row5["qica_intent_mapped"] == "知识" and row5["mapping_fallback"] is True
    # reject reasons with payload extra clamp to 4 and values survive
    pl_extra = {"intent_type": "知识查询", "suggested_method": "knowledge_retrieve",
                "knowledge_paths": ["/知识"], "confidence": 0.2, "llm_used": False,
                "llm_gate_reason": "not_called", "llm_shadow_intent": "",
                "reject_shadow": True, "reject_reasons": ["low_conf", "llm_no_valid_support", "x", "y", "z"],
                "correlation_id": "cid-rej", "channel": "fast"}
    c6 = _ctx_row("cid-rej")
    c6._on_classify_result(pl_extra)
    trace.finish("cid-rej", answer_preview="ok")
    rows6 = [json.loads(x) for x in open(trace.out_path(), encoding="utf-8") if x.strip()]
    r6 = [x for x in rows6 if x.get("correlation_id") == "cid-rej"][-1]
    assert r6["reject_shadow"] is True and len(r6["reject_reasons"]) == 4
    assert r6["reject_reasons"][0] == "low_conf"
    trace._pending.clear()
