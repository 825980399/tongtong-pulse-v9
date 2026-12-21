# -*- coding: utf-8 -*-
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

import config
from nucleus import request_arbitrator as RA
from nucleus import dialogue_state_view as DV
from nucleus import semantic_frame_v2 as SF
from nucleus.qica.IntentChannels import ALL_INTENTS


def _make_iw(order, winner=None, calls=None):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    calls = calls if calls is not None else []
    names = ("simple_query_local", "complaint_correction", "pure_emotion", "force_deep_think",
             "multi_step_task", "multi_branch_think", "branch_expand_request", "health_check",
             "deep_review_report", "meta_cognitive_report", "long_term_evolution", "rule_reason",
             "experience_route", "conflict_exclusive", "file_analysis", "code_call_chain",
             "simple_logic", "composite_logic", "symbolic_reason", "cognitive_operator")
    def _mk(nm):
        def _d(ctx):
            calls.append(nm)
            if order is not None:
                order.append(nm)
            if winner == nm:
                return {"status": nm, "answer": "stub"}
            return None
        _d.__name__ = "_detect_" + nm
        return _d
    for nm in names:
        setattr(iw, "_detect_" + nm, _mk(nm))
    return iw


def _ctx(cid="cid407", question="问题"):
    return SimpleNamespace(correlation_id=cid, question=question, user_name="小林",
                           payload={}, _reasoning_start_time=time.time(),
                           _question_complexity=0.3)


def _bare_iw():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._emit = lambda *a, **k: None
    iw._inference_count = 0
    iw._inference_cache_lock = threading.RLock()
    iw._inference_cache = {}
    iw._cache_max = 100
    iw._knowledge_version = 1
    return iw


def test_tc1_default_off_old_chain_and_no_state_prepose(monkeypatch):
    assert getattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST") is False
    assert getattr(config, "ENABLE_M49401_DIALOGUE_STATE_VIEW") is False
    assert getattr(config, "ENABLE_M49401_PROPOSAL_CONSUME") is False
    order = []
    iw = _make_iw(order)
    assert iw._ir_run_detectors(_ctx()) is None
    assert order == [nm for _, nm in RA.CURRENT_DETECTOR_CHAIN]
    # 旧链仍 meta=80 / force=95（顺序 force 在 meta 前）
    old = dict((nm, pr) for pr, nm in RA.CURRENT_DETECTOR_CHAIN)
    assert old["force_deep_think"] == 95 and old["meta_cognitive_report"] == 80
    assert order.index("force_deep_think") < order.index("meta_cognitive_report")
    # 默认关/无 view：前置不命中
    frame = SF.build_semantic_frame(raw_text="刚才那轮回答完了吗？", cid="cid407",
                                    classification={"intent_type": "状态查询",
                                                    "suggested_method": "knowledge_retrieve",
                                                    "knowledge_paths": ["/知识"], "confidence": 0.2},
                                    now=time.time())
    iw_noview = _make_iw([])
    assert iw_noview._detect_dialogue_state_query(_ctx()) is None
    assert iw_noview._m49407_priority_adjust_on() is False
    # 开关关即使有 frame 也不读取/不命中
    from nucleus.request_arbitrator import remember_shadow, clear_shadow
    clear_shadow()
    view = DV.build_dialogue_state_view(cid="cid407", snapshot={
        "last_turn": {"question": "上一轮问题", "answer_preview": "上一轮回答", "finished": True,
                      "method": "knowledge", "answer_source": "local"}})
    remember_shadow("cid407", frame=frame, view=view)
    assert iw_noview._detect_dialogue_state_query(_ctx()) is None
    # _m456_request_core 开关关不进 dialogue_state_query（原链 marker 返回）
    iw2 = _make_iw([])
    iw2._m456_intent_shadow = lambda ctx: {}
    iw2._m269_lookup_experience = lambda q: None
    iw2._ir_try_explicit_search = lambda ctx: None
    iw2._ir_run_detectors = lambda ctx: {"status": "orig_chain", "answer": "旧链"}
    r = iw2._m456_request_core(_ctx(), {})
    assert r["status"] == "orig_chain"
    clear_shadow()


def test_tc2_r32_priority_chain_tiebreaks_and_arbiter_chain(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", True, raising=False)
    expected = (
        (101, "simple_query_local"), (100.5, "complaint_correction"), (100, "pure_emotion"),
        (93, "multi_step_task"), (92, "multi_branch_think"), (91, "branch_expand_request"),
        (90, "health_check"), (85, "deep_review_report"), (85, "meta_cognitive_report"),
        (75, "force_deep_think"), (75, "long_term_evolution"), (70, "rule_reason"),
        (65, "experience_route"), (60, "conflict_exclusive"), (55, "file_analysis"),
        (50, "code_call_chain"), (48, "simple_logic"), (44, "composite_logic"),
        (42, "symbolic_reason"), (44, "cognitive_operator"))
    assert RA.R3_2_DETECTOR_CHAIN == expected
    prios = [p for p, _ in expected]
    assert 73 not in prios and 80 not in prios and 95 not in prios
    # 旧 CURRENT 链保持旧值
    old = dict((nm, pr) for pr, nm in RA.CURRENT_DETECTOR_CHAIN)
    assert old["force_deep_think"] == 95 and old["meta_cognitive_report"] == 80
    assert RA.CURRENT_DETECTOR_CHAIN[3][0] == 95
    # 真实 _ir_run_detectors 执行顺序 = R3-2 终版 20 项
    order = []
    iw = _make_iw(order)
    iw._m49401_arbitration_shadow = lambda *a, **k: None
    assert iw._ir_run_detectors(_ctx()) is None
    assert order == [nm for _, nm in expected]
    assert order.index("deep_review_report") < order.index("meta_cognitive_report")
    assert order.index("force_deep_think") < order.index("long_term_evolution")
    assert order.index("composite_logic") < order.index("cognitive_operator")
    # 真链 winner 在开/关下按各自顺序（meta 与 force 同时命中对比）
    order2 = []
    iw2 = _make_iw(order2, winner="meta_cognitive_report")
    iw2._m49401_arbitration_shadow = lambda *a, **k: None
    r2 = iw2._ir_run_detectors(_ctx())
    assert r2 and r2["status"] == "meta_cognitive_report"
    assert "force_deep_think" not in order2  # meta(85) 在 force(75) 前，force 不执行
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", False, raising=False)
    order3 = []
    iw3 = _make_iw(order3, winner="meta_cognitive_report")
    iw3._m49401_arbitration_shadow = lambda *a, **k: None
    r3 = iw3._ir_run_detectors(_ctx())
    assert r3 and r3["status"] == "meta_cognitive_report"
    assert order3.index("force_deep_think") < order3.index("meta_cognitive_report")  # 旧95先跑未命中
    # 仲裁 current_chain 真正选择 winner（非恒用旧表）
    frame = SF.build_semantic_frame(raw_text="普通中性问题", cid="c407",
                                    classification={"intent_type": "知识查询",
                                                    "suggested_method": "knowledge_retrieve",
                                                    "knowledge_paths": ["/知识"], "confidence": 0.2},
                                    now=time.time())
    cands = [{"name": "meta_cognitive_report", "matched": True},
             {"name": "force_deep_think", "matched": True}]
    assert RA.arbitrate_request(frame, None, detector_candidates=cands)["handled_by"] == "force_deep_think"
    assert RA.arbitrate_request(frame, None, detector_candidates=cands,
                                current_chain=RA.R3_2_DETECTOR_CHAIN)["handled_by"] == "meta_cognitive_report"
    assert RA.arbitrate_request(frame, None, detector_candidates=cands,
                                current_chain=RA.R3_2_DETECTOR_CHAIN)["would_handler"] == "meta_cognitive_report"
    # tie-break: force > long_term; composite > cognitive in new chain
    for a, b in (("force_deep_think", "long_term_evolution"),
                 ("composite_logic", "cognitive_operator")):
        cc = [{"name": a, "matched": True}, {"name": b, "matched": True}]
        assert RA.arbitrate_request(frame, None, detector_candidates=cc,
                                    current_chain=RA.R3_2_DETECTOR_CHAIN)["handled_by"] == a


def _dlg_view(cid="dlg:407-6", finished=True, with_last=True):
    snap = {}
    if with_last:
        snap = {"last_turn": {
            "question": "你对技术架构了解多少？",
            "answer_preview": "技术架构分为感知层、认知层与表达层，各层通过事件总线协作。",
            "finished": finished, "method": "meta_cognitive_report",
            "source": "lung", "is_remediation": False}}
    return DV.build_dialogue_state_view(cid=cid, snapshot=snap)


def _dlg_frame(cid="dlg:407-6", raw="刚才那轮回答完了吗？", **over):
    f = SF.build_semantic_frame(raw_text=raw, cid=cid, classification={
        "intent_type": "状态查询", "suggested_method": "knowledge_retrieve",
        "knowledge_paths": ["/知识"], "confidence": 0.2}, now=time.time())
    if over:
        f = dict(f); f.update(over)
    return f


def test_tc3_dlg6_real_request_core_prepositive_hit(monkeypatch):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    from nucleus.request_arbitrator import remember_shadow, clear_shadow
    from nucleus import dialogue_process_trace as TR
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", True, raising=False)
    clear_shadow()
    cid = "dlg:407-6"
    frame = _dlg_frame(cid)
    view = _dlg_view(cid)
    remember_shadow(cid, frame=frame, view=view)
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    iw._m456_intent_shadow = lambda ctx: {}
    iw._m269_lookup_experience = lambda q: None
    iw._ir_try_explicit_search = lambda ctx: None
    iw._ir_run_detectors = lambda ctx: (_ for _ in ()).throw(AssertionError("must not run detectors"))
    emits = []
    iw._emit = lambda *a, **k: emits.append((a, k))
    iw._inference_count = 0
    iw._inference_cache_lock = threading.RLock()
    iw._inference_cache = {}
    iw._cache_max = 100
    iw._knowledge_version = 1
    iw._trace_calls = []
    iw._trace_inference = lambda *a, **k: iw._trace_calls.append((a, k))
    iw._sanitize_answer = lambda t: t
    iw._evidence_conf = lambda c, src, vals: 0.95
    stamps = []
    monkeypatch.setattr(TR, "stamp", lambda cid, **kw: stamps.append((cid, kw)))
    ctx = SimpleNamespace(correlation_id=cid, question="刚才那轮回答完了吗？", user_name="小林",
                          payload={}, _reasoning_start_time=time.time(),
                          _question_complexity=0.3, _memory_context="")
    res = iw._m456_request_core(ctx, {})
    assert res and res["status"] == "dialogue_state_query", res
    assert res["method"] == "dialogue_state_query"
    ans = res["answer"]
    assert "上一轮问题：你对技术架构了解多少？" in ans
    assert "已完成" in ans and "外部生成" in ans and "meta_cognitive_report" in ans
    assert "技术架构分为感知层、认知层与表达层" in ans
    assert iw._trace_calls and iw._trace_calls[-1][0][2] == "dialogue_state_query"
    assert any(kw.get("would_handler") == "dialogue_state_query"
               and kw.get("handled_by") == "dialogue_state_query"
               and kw.get("method") == "dialogue_state_query" for _, kw in stamps)
    from nucleus.const import InferenceEvent
    assert emits and emits[-1][0][0] == InferenceEvent.RESULT
    assert emits[-1][0][1]["method"] == "dialogue_state_query"
    assert emits[-1][0][1]["answer"] == ans
    assert emits[-1][0][1]["source"] == "inner_world"
    assert iw._inference_count == 1 and iw._inference_cache
    assert DV.answer_source_of("inner_world", "dialogue_state_query") == "local"
    # 旧五 method 映射与未知→None 不变
    for _m in ("direct_answer", "meta_dialog", "experience_replay",
               "contemplation_match", "safe_fallback"):
        assert DV.answer_source_of("inner_world", _m) == "local"
    assert DV.answer_source_of("inner_world", "no_such_method") is None
    clear_shadow()


def _core_probe(iw, cid="dlg:407-6"):
    iw._m456_intent_shadow = lambda ctx: {}
    iw._m269_lookup_experience = lambda q: None
    iw._ir_try_explicit_search = lambda ctx: None
    iw._ir_run_detectors = lambda ctx: {"status": "orig_chain", "answer": "旧链"}
    ctx = SimpleNamespace(correlation_id=cid, question="刚才那轮回答完了吗？", user_name="小林",
                          payload={}, _reasoning_start_time=time.time(),
                          _question_complexity=0.3, _memory_context="")
    return iw._m456_request_core(ctx, {})


def test_tc4_no_false_positive_disabled_conditions(monkeypatch):
    from nucleus.request_arbitrator import remember_shadow, clear_shadow
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", True, raising=False)
    clear_shadow()
    base_frame = _dlg_frame("dlg:407-4")
    # 有 followup_without_antecedent 但 view 有 last_turn → 仲裁器派生 refs 命中（未误杀）
    assert "followup_without_antecedent" in (base_frame.get("risk_flags") or [])
    view_ok = _dlg_view("dlg:407-4")
    remember_shadow("dlg:407-4", frame=base_frame, view=view_ok)
    iw = _bare_iw()
    ctx_ok = SimpleNamespace(correlation_id="dlg:407-4", question="刚才那轮回答完了吗？",
                             user_name="小林", payload={}, _reasoning_start_time=time.time(),
                             _question_complexity=0.3)
    assert isinstance(iw._detect_dialogue_state_query(ctx_ok), dict)
    clear_shadow()

    # 无上一轮 view（last_turn=None）→ 不命中走原链
    cid_nov = "dlg:407-4-nov"
    view_nov = _dlg_view(cid_nov, with_last=False)
    assert view_nov.get("last_turn") is None
    remember_shadow(cid_nov, frame=_dlg_frame(cid_nov), view=view_nov)
    iw_nov = _bare_iw()
    ctx_nov = SimpleNamespace(correlation_id=cid_nov, question="刚才那轮回答完了吗？",
                              user_name="小林", payload={}, _reasoning_start_time=time.time(),
                              _question_complexity=0.3)
    assert iw_nov._detect_dialogue_state_query(ctx_nov) is None
    assert _core_probe(iw_nov, cid_nov)["status"] == "orig_chain"
    clear_shadow()

    # 逐项禁用条件：直接方法返回 None，且 _m456_request_core 不拦截走原链
    cases = [
        ("speech_act_statement", {"speech_act": "statement"}),
        ("speech_act_command", {"speech_act": "command"}),
        ("multi_goal", {"goals": [
            {"goal_id": "g1", "goal_type": "self_status", "statement": "a"},
            {"goal_id": "g2", "goal_type": "self_status", "statement": "b"}]}),
        ("zero_goal", {"goals": []}),
        ("negation_risk", {"risk_flags": ["followup_without_antecedent",
                                          "negation_may_false_positive"]}),
        ("multi_goal_risk", {"risk_flags": ["multi_goal_may_trouble_dispatch"]}),
        ("goal_execute_tool", {"goals": [
            {"goal_id": "g1", "goal_type": "execute_tool", "statement": "跑工具"}]}),
        ("goal_external_search", {"goals": [
            {"goal_id": "g1", "goal_type": "external_search", "statement": "搜网页"}]}),
    ]
    for tag, over in cases:
        cid = f"dlg:407-4-{tag}"
        fr = _dlg_frame(cid, **over)
        vw = _dlg_view(cid)
        remember_shadow(cid, frame=fr, view=vw)
        iwc = _bare_iw()
        ctxc = SimpleNamespace(correlation_id=cid, question="刚才那轮回答完了吗？",
                               user_name="小林", payload={}, _reasoning_start_time=time.time(),
                               _question_complexity=0.3)
        assert iwc._detect_dialogue_state_query(ctxc) is None, tag
        assert _core_probe(iwc, cid)["status"] == "orig_chain", tag
        clear_shadow()

    # 开关关但 view/frame 存在 → 不命中且不读取 shadow（证明开关真控）
    cid_off = "dlg:407-4-off"
    remember_shadow(cid_off, frame=_dlg_frame(cid_off), view=_dlg_view(cid_off))
    monkeypatch.setattr(config, "ENABLE_M49401_DETECTOR_PRIORITY_ADJUST", False, raising=False)
    reads = []
    real_get = RA.get_shadow
    monkeypatch.setattr(RA, "get_shadow", lambda c: (reads.append(c), real_get(c))[1])
    iwoff = _bare_iw()
    ctxoff = SimpleNamespace(correlation_id=cid_off, question="刚才那轮回答完了吗？",
                             user_name="小林", payload={}, _reasoning_start_time=time.time(),
                             _question_complexity=0.3)
    assert iwoff._detect_dialogue_state_query(ctxoff) is None
    assert reads == []
    assert _core_probe(iwoff, cid_off)["status"] == "orig_chain"
    assert reads == []
    clear_shadow()


def test_tc5_legs_query_recent_learn_log_readonly(tmp_path):
    from organs.motor.PulseLegs import PulseLegs
    now = time.time()
    log_path = tmp_path / "legs_learn_log.json"
    raw = [
        {"timestamp": now - 3600, "direction": "听", "source": "对话",
         "content_preview": "新条目" + "长" * 150, "extra": "secret", "user": "u"},
        {"timestamp": now - 86400 * 2, "direction": "说", "source": "知识",
         "content_preview": "两天前", "extra": 1},
        {"timestamp": now - 86400 * 40, "direction": "听", "source": "旧",
         "content_preview": "超30天但未超365"},
        {"timestamp": "not-a-number", "direction": "听", "source": "x",
         "content_preview": "坏时间戳"},
        {"timestamp": True, "direction": "听", "source": "x", "content_preview": "bool时间"},
        {"timestamp": None, "direction": "听", "source": "x", "content_preview": "None时间"},
        {"direction": "听", "source": "x", "content_preview": "缺时间"},
        "非dict坏项", 123, None,
    ]
    log_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    before = log_path.read_bytes()
    rows = PulseLegs.query_recent_learn_log(days=30, limit=50, path=str(log_path))
    # 默认 days=30：40天前被过滤；倒序；坏项跳过
    assert [r["content_preview"][:3] for r in rows] == ["新条目", "两天前"]
    assert all(set(r.keys()) == {"timestamp", "direction", "source", "content_preview"}
               for r in rows)
    assert len(rows[0]["content_preview"]) == 100
    assert "extra" not in rows[0] and "user" not in rows[0]
    assert rows[0]["direction"] == "听" and rows[0]["source"] == "对话"
    # days=365 包含 40 天前；days=1 仅剩 1 小时内；非法/None days→30
    r365 = PulseLegs.query_recent_learn_log(days=365, limit=50, path=str(log_path))
    assert len(r365) == 3 and r365[-1]["content_preview"] == "超30天但未超365"
    r1 = PulseLegs.query_recent_learn_log(days=1, limit=50, path=str(log_path))
    assert len(r1) == 1 and r1[0]["content_preview"].startswith("新条目")
    r0 = PulseLegs.query_recent_learn_log(days=0, limit=50, path=str(log_path))
    assert len(r0) == 1
    rnone = PulseLegs.query_recent_learn_log(days=None, limit=None, path=str(log_path))
    assert len(rnone) == 2
    rbad = PulseLegs.query_recent_learn_log(days="abc", limit="bad", path=str(log_path))
    assert len(rbad) == 2
    # limit clamp 1..50；60 条取最新 50 条且倒序
    many = [{"timestamp": now - i * 60, "direction": "听", "source": "s",
             "content_preview": f"第{i}条"} for i in range(60)]
    many_path = tmp_path / "many.json"
    many_path.write_text(json.dumps(many, ensure_ascii=False), encoding="utf-8")
    many_before = many_path.read_bytes()
    rlim = PulseLegs.query_recent_learn_log(days=30, limit=999, path=str(many_path))
    assert len(rlim) == 50
    assert [r["content_preview"] for r in rlim[:3]] == ["第0条", "第1条", "第2条"]
    assert rlim == sorted(rlim, key=lambda r: r["timestamp"], reverse=True)
    assert len(PulseLegs.query_recent_learn_log(days=30, limit=0, path=str(many_path))) == 1
    assert len(PulseLegs.query_recent_learn_log(days=30, limit=None, path=str(many_path))) == 50
    assert many_path.read_bytes() == many_before
    # 非 list / 损坏 JSON / 缺失文件 / 目录路径 → 安全 []
    dict_path = tmp_path / "dict.json"
    dict_path.write_text(json.dumps({"a": 1}), encoding="utf-8")
    assert PulseLegs.query_recent_learn_log(path=str(dict_path)) == []
    bad_path = tmp_path / "bad.json"
    bad_path.write_text("{not-json", encoding="utf-8")
    assert PulseLegs.query_recent_learn_log(path=str(bad_path)) == []
    assert PulseLegs.query_recent_learn_log(path=str(tmp_path / "missing.json")) == []
    assert PulseLegs.query_recent_learn_log(path=str(tmp_path)) == []
    # 只读：调用前后文件字节完全不变
    assert log_path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "bad.json", "dict.json", "legs_learn_log.json", "many.json"]
