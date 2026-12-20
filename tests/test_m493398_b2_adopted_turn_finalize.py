# -*- coding: utf-8 -*-
import json
import threading
import time
from collections import deque

import pytest

from organs.brain.PulseCortex import PulseCortex
from nucleus.const import Event, MouthEvent


class _IW:
    def __init__(self):
        self.calls = []

    def _record_conversation(self, *a, **k):
        self.calls.append((a, k))


def _ctx(cid, **over):
    d = {"content": f"问题-{cid}", "user_name": "小林", "timestamp": time.time(),
         "file_paths": [], "code_blocks": []}
    d.update(over)
    return d


def _cortex():
    c = PulseCortex.__new__(PulseCortex)
    c.qica = object()
    c.inner_world = _IW()
    c._pending_messages = {}
    c._pending_inner_world = {}
    c._m345_dialog_ctx = {}
    c._m345_ledgered = {}
    c._m345_lock = threading.Lock()
    c._m387_user_turn_open = {}
    c._remediation_pending = set()
    c._remediation_lock_time = {}
    c._remediation_lock_extra = {}
    c._remediation_lock_meta = {}
    c._latest_correlation_id = ""
    c._active_correlation_id = ""
    c._cancelled_correlations = deque(maxlen=200)
    c._cancelled_correlation_set = set()
    c._dialog_queue = deque(maxlen=1000)
    c._dialog_max_queue = 8
    c._dialog_output_done = deque(maxlen=200)
    c._dialog_output_done_set = set()
    c._dialog_guard_stats = {"checked": 0, "dropped_cancelled": 0, "dropped_stale": 0,
                             "queued": 0, "hint_sent": 0}
    c._delegate_pending = {}
    c._delegate_stats = {"registered": 0, "settled_reply": 0, "timeout": 0,
                         "suppressed": 0, "settled_arb_rejected": 0}
    c._turn_emit_seen = {}
    c._turn_emit_lock = threading.Lock()
    c._turn_emit_dedup_count = 0
    c._decision_count = 0
    c._emits = []
    c._logs = []
    c._emit = lambda et, payload=None, **k: c._emits.append((et, dict(payload or {}), k))
    c._log = lambda lvl, msg, *a, **k: c._logs.append(str(msg))
    c._log_ignored_exception = lambda e, where="": c._logs.append(f"{where}:{type(e).__name__}:{e}")
    c._m487_dialog_trace = lambda *a, **k: None
    c._m49313_context_organ = lambda user=None: None
    c._m458_settle_calls = []
    _orig_settle = c._m458_settle_delegate
    def _settle_spy(cid, reason="reply"):
        c._m458_settle_calls.append((cid, reason))
        return _orig_settle(cid, reason)
    c._m458_settle_delegate = _settle_spy
    return c


def _queued_bc(c, a="cid-A"):
    c._active_correlation_id = a
    c._latest_correlation_id = a
    c._pending_messages["cid-B"] = {"content": "B 的问题", "user_name": "小林"}
    c._pending_messages["cid-C"] = {"content": "C 的问题", "user_name": "小林"}
    c._dialog_queue.extend(["cid-B", "cid-C"])


def test_t1_reply_b2_adopted_finalizes_done_settle_and_dispatches_head_once():
    c = _cortex()
    cid = "cid-A"
    c._pending_inner_world[cid] = _ctx(cid)
    c._m345_dialog_ctx[cid] = {"question": "A 的问题", "user_name": "小林", "ts": time.time()}
    c._m387_user_turn_open[cid] = time.time()
    c._delegate_pending[cid] = {"deadline": time.time() + 60, "ts": time.time()}
    _queued_bc(c, cid)
    r = c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "b2_adopted",
        "content": "这是 b2_adopted 采纳即发的终答内容，只输出一次。", "user_name": "小林"}})
    assert r["status"] == "output_done_acked"
    assert cid in c._dialog_output_done_set and len(c._dialog_output_done_set) == 1
    assert c._m458_settle_calls == [(cid, "reply")]
    assert cid not in c._delegate_pending and cid not in c._m387_user_turn_open
    assert c._active_correlation_id == "cid-B"
    assert list(c._dialog_queue) == ["cid-C"]
    disp = [p for et, p, _ in c._emits if et == Event.SEMANTIC_CLASSIFY]
    assert len(disp) == 1 and disp[0]["correlation_id"] == "cid-B"
    assert len(c.inner_world.calls) == 1


def test_t2_already_spoken_res_finishes_trace_once_and_finalizes(monkeypatch):
    c = _cortex()
    cid = "cid-T2"
    c._pending_inner_world[cid] = _ctx(
        cid, qica_intent_raw_before_llm="身份确认",
        llm_proposal={"external_unverified": True, "applied": False},
        llm_applied=False, llm_reject_reason="R0_shadow_only")
    c._m345_dialog_ctx[cid] = {"question": "T2 问题", "user_name": "小林", "ts": time.time()}
    c._m387_user_turn_open[cid] = time.time()
    c._delegate_pending[cid] = {"deadline": time.time() + 60, "ts": time.time()}
    calls = []
    from nucleus import dialogue_process_trace as tr
    monkeypatch.setattr(tr, "finish", lambda _cid, **kw: calls.append((_cid, kw)) or {"ok": True})
    r = c._on_inference_result({
        "correlation_id": cid, "already_spoken": True,
        "method": "meta_cognitive_report",
        "answer": "已由采纳即发发出的真实答案，长度足够用于预览。",
        "evidence_count": 2})
    assert r == {"status": "already_spoken_acked", "correlation_id": cid}
    assert cid not in c._pending_inner_world
    assert len(calls) == 1
    _cid, kw = calls[0]
    assert _cid == cid and kw["method"] == "meta_cognitive_report"
    assert kw["answer_preview"].startswith("已由采纳即发发出的真实答案")
    assert isinstance(kw["latency_ms"], float) and kw["latency_ms"] >= 0.0
    assert kw["evidence_count"] == 2
    assert kw["qica_intent_raw_before_llm"] == "身份确认"
    assert kw["llm_proposal"]["applied"] is False
    assert kw["llm_applied"] is False and kw["llm_reject_reason"] == "R0_shadow_only"
    assert cid in c._dialog_output_done_set
    assert cid not in c._m387_user_turn_open and cid not in c._delegate_pending
    assert len(c.inner_world.calls) == 1


def _trace_env(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    import config
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    from nucleus import dialogue_process_trace as tr
    tr._pending.clear()
    tr.begin("cid-A", "A 的问题", "小林")
    tr.stamp("cid-A", qica_intent_raw_before_llm="身份确认",
             llm_proposal={"external_unverified": True, "applied": False,
                           "reject_reason": "R0_shadow_only"},
             llm_applied=False, llm_reject_reason="R0_shadow_only")
    return tr


def test_t3_order_a_reply_then_result_no_second_dispatch_and_trace_r0(tmp_path, monkeypatch):
    tr = _trace_env(tmp_path, monkeypatch)
    c = _cortex(); cid = "cid-A"
    c._pending_inner_world[cid] = _ctx(cid)
    c._m345_dialog_ctx[cid] = {"question": "A 的问题", "user_name": "小林", "ts": time.time()}
    c._m387_user_turn_open[cid] = time.time()
    c._delegate_pending[cid] = {"deadline": time.time() + 60, "ts": time.time()}
    _queued_bc(c, cid)
    c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "b2_adopted", "content": "A 的 b2 终答，输出一次。"}})
    assert c._active_correlation_id == "cid-B" and list(c._dialog_queue) == ["cid-C"]
    assert len(c._m458_settle_calls) == 1
    r = c._on_inference_result({"correlation_id": cid, "already_spoken": True,
                                "method": "meta_cognitive_report", "answer": "A 的 b2 终答，输出一次。"})
    assert r["status"] == "already_spoken_acked"
    assert list(c._dialog_queue) == ["cid-C"]  # 不再派发 C
    assert "cid-B" not in c._dialog_output_done_set
    assert c._active_correlation_id == "cid-B"
    assert len(c._m458_settle_calls) == 1
    assert len(c.inner_world.calls) == 1  # 记忆只落一次
    rows = [json.loads(x) for x in open(tr.out_path(), encoding="utf-8") if x.strip()]
    a_rows = [x for x in rows if x.get("correlation_id") == cid and x.get("stage") == "finished"]
    assert len(a_rows) == 1
    assert a_rows[0]["method"] == "meta_cognitive_report"
    assert a_rows[0]["qica_intent_raw_before_llm"] == "身份确认"
    assert a_rows[0]["llm_proposal"]["external_unverified"] is True
    assert a_rows[0]["llm_applied"] is False and a_rows[0]["llm_reject_reason"] == "R0_shadow_only"
    tr._pending.clear()


def test_t4_order_b_result_first_then_reply_no_duplicate_side_effects(tmp_path, monkeypatch):
    tr = _trace_env(tmp_path, monkeypatch)
    c = _cortex(); cid = "cid-A"
    c._pending_inner_world[cid] = _ctx(cid)
    c._m345_dialog_ctx[cid] = {"question": "A 的问题", "user_name": "小林", "ts": time.time()}
    c._m387_user_turn_open[cid] = time.time()
    c._delegate_pending[cid] = {"deadline": time.time() + 60, "ts": time.time()}
    _queued_bc(c, cid)
    r = c._on_inference_result({"correlation_id": cid, "already_spoken": True,
                                "method": "meta_cognitive_report",
                                "answer": "RESULT 先到的真实终答，足够长度。"})
    assert r["status"] == "already_spoken_acked"
    assert cid in c._dialog_output_done_set
    assert c._active_correlation_id == "cid-B" and list(c._dialog_queue) == ["cid-C"]
    assert len(c._m458_settle_calls) == 1
    assert len(c.inner_world.calls) == 1
    # 后到的 b2 REPLY 不得重复 settle / finish / 记忆 / 派发 C
    c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "b2_adopted",
        "content": "RESULT 先到的真实终答，足够长度。"}})
    assert len(c._m458_settle_calls) == 1
    assert len(c.inner_world.calls) == 1
    assert list(c._dialog_queue) == ["cid-C"]
    assert "cid-B" not in c._dialog_output_done_set
    assert c._active_correlation_id == "cid-B"
    rows = [json.loads(x) for x in open(tr.out_path(), encoding="utf-8") if x.strip()]
    a_rows = [x for x in rows if x.get("correlation_id") == cid and x.get("stage") == "finished"]
    assert len(a_rows) == 1
    assert a_rows[0]["qica_intent_raw_before_llm"] == "身份确认"
    tr._pending.clear()


def test_t5_mark_done_idempotent_single_append_single_dispatch():
    c = _cortex(); cid = "cid-A"
    c._pending_messages["cid-B"] = {"content": "B", "user_name": "小林"}
    c._pending_messages["cid-C"] = {"content": "C", "user_name": "小林"}
    c._dialog_queue.extend(["cid-B", "cid-C"])
    # 无外层 done 拦截，直接验证 mark 自身幂等
    c._m458_settle_delegate = lambda *a, **k: True
    dispatch_n = []
    orig_dispatch = c._dispatch_queued_dialog
    def _disp_spy():
        dispatch_n.append(1)
        return orig_dispatch()
    c._dispatch_queued_dialog = _disp_spy
    assert c._dialog_mark_output_done(cid) is True
    assert c._dialog_mark_output_done(cid) is False
    assert list(c._dialog_output_done) == [cid]
    assert len(c._dialog_output_done_set) == 1
    assert len(dispatch_n) == 1 and c._active_correlation_id == "cid-B"
    assert list(c._dialog_queue) == ["cid-C"]
    # 已有 done 再收 b2 REPLY 不再副作用
    c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "b2_adopted", "content": "重复终答不应再派发"}})
    assert len(dispatch_n) == 1 and list(c._dialog_queue) == ["cid-C"]


def test_t6_hint_progress_not_finalized_and_queue_still_queues_while_active():
    c = _cortex(); cid = "cid-A"
    c._active_correlation_id = cid; c._latest_correlation_id = cid
    c._pending_messages["cid-B"] = {"content": "B", "user_name": "小林"}
    c._m387_user_turn_open[cid] = time.time()
    c._delegate_pending[cid] = {"deadline": time.time() + 60, "ts": time.time()}
    r1 = c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "cortex", "content": "正在处理上一个问题，请稍候",
        "is_queue_hint": True, "is_progress": True}})
    assert r1["status"] == "progress_acked"
    r2 = c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "lung", "content": "进度提示",
        "is_progress": True}})
    assert r2["status"] == "progress_acked"
    assert cid not in c._dialog_output_done_set
    assert c._m458_settle_calls == []
    assert cid in c._m387_user_turn_open and cid in c._delegate_pending
    assert list(c._dialog_queue) == [] and c._active_correlation_id == cid
    # Active 仍在途 → 新输入按原 queue 策略排队
    rr = c._dialog_register_input("cid-B")
    assert rr["action"] == "queued" and list(c._dialog_queue) == ["cid-B"]


def test_t7_real_b2_chain_output_once_trace_finished_and_next_input_dispatch(tmp_path, monkeypatch):
    tr = _trace_env(tmp_path, monkeypatch)
    from organs.brain.pulse_inner_world_support import PulseInnerWorldSupportMixin as M
    c = _cortex(); cid = "cid-A"
    c._active_correlation_id = cid; c._latest_correlation_id = cid
    c._pending_inner_world[cid] = _ctx(cid)
    c._m345_dialog_ctx[cid] = {"question": "请做健康检查并汇报", "user_name": "小林", "ts": time.time()}
    c._m387_user_turn_open[cid] = time.time()
    c._delegate_pending[cid] = {"deadline": time.time() + 60, "ts": time.time()}
    text = "这是健康检查采纳即发的完整回答，长度超过二十字，只输出一次，随后应放行队列。"
    sup = M.__new__(M); sup._inference_count = 0
    sup._log = lambda *a, **k: None
    sup._QICA_METHOD_HANDLERS = {"health_check": "_h"}
    sup._h = lambda q: text
    sup._m351_active_cid = cid
    sup._speaks = []
    sup._emit = lambda et, payload=None, **k: sup._speaks.append((et, dict(payload or {})))
    extra = sup._execute_qica_method("health_check", "请做健康检查并汇报", "小林", cid=cid)
    assert extra and extra["answer"] == text
    speaks = [p for et, p in sup._speaks if et == MouthEvent.SPEAK]
    assert len(speaks) == 1 and speaks[0]["source"] == "b2_adopted" and speaks[0]["content"] == text
    # Mouth 语义下 b2_adopted SPEAK → REPLY；送入 Cortex 销账
    c.on_pulse({"event_type": MouthEvent.REPLY, "payload": {
        "correlation_id": cid, "source": "b2_adopted", "content": text, "user_name": "小林"}})
    c._on_inference_result({"correlation_id": cid, "already_spoken": True,
                            "method": "health_check", "answer": text})
    assert cid in c._dialog_output_done_set
    assert len(c._m458_settle_calls) == 1 and len(c.inner_world.calls) == 1
    rows = [json.loads(x) for x in open(tr.out_path(), encoding="utf-8") if x.strip()]
    a_rows = [x for x in rows if x.get("correlation_id") == cid and x.get("stage") == "finished"]
    assert len(a_rows) == 1 and a_rows[0]["method"] == "health_check"
    # 下一轮输入不再被已完成的 A 挡住 → dispatch，而非 queued
    nxt = c._dialog_register_input("cid-B")
    assert nxt["action"] == "dispatch", nxt
    assert c._active_correlation_id == "cid-B"
    assert "cid-B" not in c._dialog_output_done_set
    assert len(speaks) == 1
    tr._pending.clear()
