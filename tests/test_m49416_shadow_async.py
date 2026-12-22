# -*- coding: utf-8 -*-
"""★493.416 影子 LLM 异步化 / 旁路 / 线程安全 回归用例（T01~T14、T17、T18）。

全部 fake/monkeypatch/临时目录；不联网、不调真实模型、不写生产 data。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus._silent_except import silent_exc
from organs.brain import PulseSemanticComprehension as PSM
from nucleus.qica.IntentChannels import ALL_INTENTS


def _bare_sem(local_intent="知识查询", local_method="knowledge_retrieve",
              local_paths=None, local_conf=0.20, llm=None):
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s._lessons = {}
    s._lessons_lock = threading.Lock()
    s._lessons_file = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "_unused_m49416_lessons.json")
    s._lesson_count = 0
    s._lesson_feedback_counter = 0
    s._lesson_feedback_interval = 5
    s._vl_hub = None
    s._api_lock = threading.Lock()
    s._api_call_window_start = 0.0
    s._api_call_count = 0
    s._llm_call_count = 0
    s.emits = []
    s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._save_lessons = lambda: None
    s._record_growth_comparison = lambda *a, **k: None
    s._feedback_lessons_to_qica = lambda: None
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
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
        model_name = "fake-model"
    s.lung = _Lung()
    return s


def _reset_gate_windows():
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    if hasattr(PSM, "_M416_TPL_WIN"):
        PSM._M416_TPL_WIN.clear()
    if hasattr(PSM, "_M416_W1_HITS"):
        PSM._M416_W1_HITS = 0


def _set_new_flags(monkeypatch, async_on=False, override=True,
                   override_consume=False, consume=False):
    monkeypatch.setattr(config, "ENABLE_M49416_SEMANTIC_SHADOW_ASYNC", async_on, raising=False)
    monkeypatch.setattr(config, "M49416_SHADOW_DEADLINE_S", 8.0, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49416_GATE_WINDOW_OBSERVE", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49416_GATE_WINDOW_ENFORCE", False, raising=False)
    monkeypatch.setattr(config, "M49416_W1_EXEMPT_INTENTS",
                        ("时间日程", "状态查询", "健康检查", "身份确认"), raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", override, raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME",
                        override_consume, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", consume, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR", False, raising=False)
    monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_PCT", 0, raising=False)


def _run_handler(s, q="测试问题", cid=None, session_id="sess-1"):
    s.emits.clear()
    _cid = cid or f"cid-{time.time_ns()}"
    t0 = time.perf_counter()
    r = s._on_semantic_classify({
        "content": q, "user_name": "小林", "correlation_id": _cid,
        "session_id": session_id})
    dt = time.perf_counter() - t0
    p = [x[1] for x in s.emits if "classify" in str(x[0]).lower()][-1]
    return r, p, dt


def _wait_until(pred, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def _side_rows():
    from nucleus import dialogue_process_trace as tr
    return tr.shadow_async_read_day()


def _llm_ok(intent="概念解释", conf=0.9, method="knowledge_retrieve",
            paths=None):
    return {"intent": intent, "confidence": conf, "method": method,
            "paths": list(paths if paths is not None else ["/知识"])}


class TestS1ThreadSafety:
    def test_t12_lessons_concurrent_record_and_history_similarity(self):
        """★493.416补正 B2：真实 `_record_lesson`+`_get_history_similarity` 并发（只 mock 落盘/反馈）。"""
        s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
        s._lessons = {}
        s._lessons_lock = threading.Lock()
        s._lesson_count = 0
        s._lesson_feedback_counter = 0
        s._lesson_feedback_interval = 5
        s._vl_hub = None
        s.qica = None
        s._save_lessons = lambda: None
        s._record_growth_comparison = lambda *a, **k: None
        s._feedback_lessons_to_qica = lambda: None
        s._log = lambda *a, **k: None
        errors = []
        vals = []
        n = 220

        def writer():
            try:
                for i in range(n):
                    s._record_lesson(
                        f"并发内容样本{i}", "知识查询", "knowledge_retrieve", ["/知识"],
                        {"intent": "知识查询", "method": "knowledge_retrieve",
                         "paths": ["/知识"], "confidence": 0.8},
                        0.5, "test", feedback=False)
            except Exception as e:  # pragma: no cover
                errors.append(repr(e))

        def reader():
            try:
                for i in range(n):
                    vals.append(s._get_history_similarity(f"并发内容样本{i}"))
            except Exception as e:  # pragma: no cover
                errors.append(repr(e))

        t1 = threading.Thread(target=writer)
        t2 = threading.Thread(target=reader)
        t1.start(); t2.start(); t1.join(); t2.join()
        assert not errors, errors
        assert len(vals) == n
        assert all(isinstance(v, float) and 0.0 <= v <= 1.0 for v in vals)
        assert 0 < len(s._lessons) <= 200, len(s._lessons)
        assert s._lesson_count >= n, s._lesson_count

    def test_t13_m337_and_same_win_clear_concurrent(self, monkeypatch):
        """★493.416补正 B2：真并发三闸（多线程混合同判/异判/session）+ 锁内 clear。"""
        PSM._M416_W1_HITS = 0
        PSM._M416_W1_EMPTY_EXEMPT_WARNED = False
        _set_new_flags(monkeypatch, async_on=False)
        _reset_gate_windows()
        errors = []
        try:
            s = PSM.PulseSemanticComprehension
            enum = list(ALL_INTENTS)

            def caller(tid: int):
                try:
                    for i in range(150):
                        llm_i = enum[(i + tid) % len(enum)]
                        local_i = llm_i if (i % 5 == 0) else enum[(i + tid + 3) % len(enum)]
                        local_c = 0.30 + (i % 3) * 0.02
                        llm_c = 0.55 + (i % 7) * 0.03
                        s._m337_override_allowed(
                            local_i, local_c, llm_i, llm_c, enum,
                            session_key=f"sess-{tid % 2}")
                except Exception as e:  # pragma: no cover
                    errors.append(repr(e))

            def clearer():
                try:
                    for _ in range(120):
                        with PSM._M348_LOCK:
                            PSM._M351_SAME_WIN.clear()
                        time.sleep(0.0005)
                except Exception as e:  # pragma: no cover
                    errors.append(repr(e))

            threads = [threading.Thread(target=caller, args=(i,)) for i in range(3)]
            threads.append(threading.Thread(target=clearer))
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert not errors, errors
            assert len(PSM._M351_SAME_WIN) <= 20, len(PSM._M351_SAME_WIN)
            assert len(PSM._M348_WIN) <= PSM._M348_WIN_CAP, len(PSM._M348_WIN)
            assert len(PSM._M416_TPL_WIN) <= 64, len(PSM._M416_TPL_WIN)
            for _bucket, _win in PSM._M416_TPL_WIN.items():
                assert len(_win) <= 8, (_bucket, len(_win))
        finally:
            _reset_gate_windows()


class TestShadowAsync:
    def test_t01_default_all_off_sync_baseline(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=False)
        llm = _llm_ok()
        s = _bare_sem(local_intent="知识查询", local_conf=0.20, llm=llm)
        try:
            r, p, _dt = _run_handler(s, cid="cid_t01")
            assert r.get("status") == "classified"
            assert p.get("llm_gate_reason") != "shadow_async_pending"
            assert isinstance(p.get("llm_proposal"), dict) and p["llm_proposal"]
            assert p.get("llm_applied") is False
            assert _side_rows() == [], "默认全关不得写旁路"
        finally:
            s._m416_shutdown()

    def test_t02_async_pending_fast_return(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)
        llm = _llm_ok()

        def slow_llm(content, user_name):
            time.sleep(0.45)
            return llm

        s = _bare_sem(local_intent="知识查询", local_conf=0.20, llm=llm)
        s._call_llm_for_semantics = slow_llm
        try:
            r, p, dt = _run_handler(s, cid="cid_t02")
            assert dt < 0.30, f"异步轮应快速返回，dt={dt:.3f}s"
            assert r.get("status") == "classified"
            assert p.get("llm_used") is True
            assert p.get("llm_gate_reason") == "shadow_async_pending"
            assert p.get("llm_shadow_intent") == ""
            assert p.get("llm_proposal") is None
            assert p.get("llm_applied") is False
            assert p.get("llm_reject_reason") == ""
            assert "llm_no_valid_support" not in (p.get("reject_reasons") or [])
            assert _wait_until(lambda: any(
                row.get("correlation_id") == "cid_t02" for row in _side_rows()), 3.0)
            rows = [x for x in _side_rows() if x.get("correlation_id") == "cid_t02"]
            assert len(rows) == 1 and rows[0].get("state") == "done", rows
            assert rows[0].get("applied") is False
        finally:
            s._m416_shutdown()

    def test_t03_same_cid_dedup_side_one_done_row(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)

        def slow_llm(content, user_name):
            time.sleep(0.15)
            return _llm_ok()

        s = _bare_sem(local_intent="知识查询", local_conf=0.20)
        s._call_llm_for_semantics = slow_llm
        ctx = {
            "correlation_id": "cid_t03", "content": "去重测试", "user_name": "小林",
            "local_intent": "知识查询", "local_method": "knowledge_retrieve",
            "local_paths": ["/知识"], "local_conf": 0.20,
            "session_key": "sess-t03", "before": {}, "reason": "low_confidence",
            "enum": list(ALL_INTENTS),
        }
        try:
            r1 = s._m416_submit_shadow(dict(ctx))
            r2 = s._m416_submit_shadow(dict(ctx))
            assert r1.get("status") == "accepted" and r1.get("dedup") is False, r1
            assert r2.get("status") == "accepted" and r2.get("dedup") is True, r2
            assert _wait_until(lambda: any(
                x.get("correlation_id") == "cid_t03" and x.get("state") == "done"
                for x in _side_rows()), 3.0)
            rows = [x for x in _side_rows() if x.get("correlation_id") == "cid_t03"]
            assert len(rows) == 1 and rows[0].get("state") == "done", rows
            # ★493.416补正 B4：状态与旁路一致；上限 256；done 不被后到 pending/dedup 覆盖
            assert s._m416_shadow_state("cid_t03").get("state") == "done"
            for _i in range(300):
                s._m416_state_set(f"cap-{_i}", "done")
            assert len(s._m416_states) <= 256, len(s._m416_states)
            assert s._m416_shadow_state("cap-0") == {}
            s._m416_state_set("cid_guard_done", "done")
            s._m416_state_set_open("cid_guard_done", "pending")
            s._m416_state_set_open("cid_guard_done", "dedup")
            assert s._m416_shadow_state("cid_guard_done").get("state") == "done"
            _orig_get = s._m416_get_executor

            class _FakeEx:
                def submit(self_inner, key, fn, *a, **k):
                    return {"status": "accepted", "dedup": True, "key": key}

            s._m416_get_executor = lambda: _FakeEx()
            try:
                s._m416_submit_shadow({
                    "correlation_id": "cid_guard_done", "content": "x",
                    "local_intent": "知识查询", "local_conf": 0.2,
                    "session_key": "s", "enum": list(ALL_INTENTS)})
            finally:
                s._m416_get_executor = _orig_get
            assert s._m416_shadow_state("cid_guard_done").get("state") == "done"
        finally:
            s._m416_shutdown()

    def test_t04_queue_full_rejected_side_and_main_pending(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)
        from nucleus.async_ops import BoundedAsyncExecutor
        release = threading.Event()
        started = threading.Event()
        s = _bare_sem(local_intent="知识查询", local_conf=0.20, llm=_llm_ok())
        ex = BoundedAsyncExecutor(max_workers=1, max_queue=1)
        s._m416_executor = ex

        def _block():
            started.set()
            release.wait(timeout=3.0)

        try:
            ex.submit("block", _block)
            assert started.wait(timeout=1.0)
            # 占满 max_queue=1：再塞一条排队任务（worker 正被 block 占住）
            ex.submit("fill", lambda: None)
            r, p, _dt = _run_handler(s, cid="cid_t04")
            assert r.get("status") == "classified"
            assert p.get("llm_gate_reason") == "shadow_async_pending"
            assert p.get("llm_proposal") is None and p.get("llm_applied") is False
            assert _wait_until(lambda: any(
                x.get("correlation_id") == "cid_t04" and x.get("state") == "rejected"
                for x in _side_rows()), 2.0)
            rows = [x for x in _side_rows() if x.get("correlation_id") == "cid_t04"]
            assert len(rows) == 1
            assert rows[0].get("reject_reason") == "queue_full", rows
            assert rows[0].get("gate_ok") is None
            assert s._m416_shadow_state("cid_t04").get("state") == "rejected"
        finally:
            release.set()
            try:
                ex.shutdown()
            except Exception as _e_clean:
                silent_exc(_e_clean, where="test_m49416::t04.cleanup", level="debug")

    def test_t05_deadline_timeout_discards_result(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)
        monkeypatch.setattr(config, "M49416_SHADOW_DEADLINE_S", 0.05, raising=False)

        def slow_llm(content, user_name):
            time.sleep(0.22)
            return _llm_ok()

        s = _bare_sem(local_intent="知识查询", local_conf=0.20)
        s._call_llm_for_semantics = slow_llm
        try:
            _r, p, _dt = _run_handler(s, cid="cid_t05")
            assert p.get("llm_gate_reason") == "shadow_async_pending"
            assert _wait_until(lambda: any(
                x.get("correlation_id") == "cid_t05" and x.get("state") == "timeout"
                for x in _side_rows()), 3.0)
            rows = [x for x in _side_rows() if x.get("correlation_id") == "cid_t05"]
            assert len(rows) == 1, rows
            row = rows[0]
            assert row.get("state") == "timeout"
            assert row.get("reject_reason") == "shadow_timeout"
            assert row.get("gate_ok") is None
            assert row.get("llm_intent") == ""
            assert row.get("proposal_digest") == ""
            assert row.get("applied") is False
        finally:
            s._m416_shutdown()

    def test_t06_worker_error_isolated(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)

        def boom(content, user_name):
            raise RuntimeError("shadow_boom")

        s = _bare_sem(local_intent="知识查询", local_conf=0.20)
        s._call_llm_for_semantics = boom
        try:
            r, p, _dt = _run_handler(s, cid="cid_t06")
            assert r.get("status") == "classified"
            assert p.get("llm_gate_reason") == "shadow_async_pending"
            assert _wait_until(lambda: any(
                x.get("correlation_id") == "cid_t06" and x.get("state") == "error"
                for x in _side_rows()), 3.0)
            rows = [x for x in _side_rows() if x.get("correlation_id") == "cid_t06"]
            assert len(rows) == 1
            assert rows[0].get("state") == "error"
            assert str(rows[0].get("reject_reason")).startswith("error:")
        finally:
            s._m416_shutdown()

    def test_t07_main_trace_finished_before_worker_no_stamp(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)
        from nucleus import dialogue_process_trace as tr
        release = threading.Event()
        started = threading.Event()

        def blocked_llm(content, user_name):
            started.set()
            release.wait(timeout=3.0)
            return _llm_ok()

        s = _bare_sem(local_intent="知识查询", local_conf=0.20)
        s._call_llm_for_semantics = blocked_llm
        cid = "cid_t07"
        try:
            _r, p, _dt = _run_handler(s, cid=cid)
            assert started.wait(timeout=1.0), "worker 未开始"
            tr.begin(cid, "测试问题", "小林")
            tr.stamp(
                cid,
                intent_type=p.get("intent_type"),
                intent_confidence=p.get("confidence"),
                suggested_method=p.get("suggested_method"),
                knowledge_paths=p.get("knowledge_paths"),
                llm_used=p.get("llm_used"),
                llm_gate_reason=p.get("llm_gate_reason"),
                llm_shadow_intent=p.get("llm_shadow_intent"),
                reject_shadow=p.get("reject_shadow"),
                reject_reasons=p.get("reject_reasons"),
                qica_intent_raw_before_llm=p.get("qica_intent_raw_before_llm"),
                llm_proposal=p.get("llm_proposal"),
                llm_applied=p.get("llm_applied"),
                llm_reject_reason=p.get("llm_reject_reason"),
            )
            tr.finish(cid)
            counts = {"stamp": 0, "finish": 0}
            orig_stamp, orig_finish = tr.stamp, tr.finish

            def _spy_stamp(*a, **k):
                counts["stamp"] += 1
                return orig_stamp(*a, **k)

            def _spy_finish(*a, **k):
                counts["finish"] += 1
                return orig_finish(*a, **k)

            monkeypatch.setattr(tr, "stamp", _spy_stamp)
            monkeypatch.setattr(tr, "finish", _spy_finish)
            release.set()
            assert _wait_until(lambda: any(
                x.get("correlation_id") == cid and x.get("state") == "done"
                for x in _side_rows()), 3.0)
            assert counts["stamp"] == 0, "worker 禁止调用 stamp"
            assert counts["finish"] == 0, "worker 禁止调用 finish"
            main_path = tr.out_path()
            lines = [json.loads(x) for x in open(main_path, encoding="utf-8")
                     if x.strip()]
            rows = [x for x in lines if x.get("correlation_id") == cid]
            assert len(rows) == 1, rows
            assert rows[0].get("llm_gate_reason") == "shadow_async_pending"
            side = [x for x in _side_rows() if x.get("correlation_id") == cid]
            assert len(side) == 1 and side[0].get("state") == "done"
        finally:
            release.set()
            try:
                tr._pending.clear()
            except Exception as _e_clean:
                silent_exc(_e_clean, where="test_m49416::t07.cleanup", level="debug")
            s._m416_shutdown()

    def test_t08_final_answer_four_fields_unchanged(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)
        from nucleus import dialogue_process_trace as tr
        s = _bare_sem(local_intent="知识查询", local_paths=["/知识"], local_conf=0.20)
        try:
            _r, p, _dt = _run_handler(s, cid="cid_t08")
            assert p.get("llm_gate_reason") == "shadow_async_pending"
            ff = tr.build_final_answer_fields(payload=p)
            assert ff.get("final_answer_source") == "local", ff
            assert ff.get("final_answer_evidence_list") == [], ff
            assert ff.get("applied_proposals") == [], ff
            assert ff.get("external_unverified") is False, ff
            assert _wait_until(lambda: any(
                x.get("correlation_id") == "cid_t08" for x in _side_rows()), 2.0)
        finally:
            s._m416_shutdown()

    def test_t09_finish_trace_once_idempotent(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        from nucleus import dialogue_process_trace as tr
        from organs.brain.PulseCortex import PulseCortex
        c = PulseCortex.__new__(PulseCortex)
        c._m49398_log_ignored = lambda *a, **k: None
        cid = "cid_t09"
        tr.begin(cid, "测试", "小林")
        try:
            c._m49398_finish_trace_once(cid, {"answer": "首次", "method": "rule_reason"})
            c._m49398_finish_trace_once(cid, {"answer": "第二次", "method": "rule_reason"})
            lines = [json.loads(x) for x in open(tr.out_path(), encoding="utf-8")
                     if x.strip()]
            rows = [x for x in lines if x.get("correlation_id") == cid]
            assert len(rows) == 1, rows
            assert rows[0].get("answer_preview") == "首次"
        finally:
            try:
                tr._pending.clear()
            except Exception as _e_clean:
                silent_exc(_e_clean, where="test_m49416::t09.cleanup", level="debug")

    def test_t10_override_off_forces_sync_warning_once(self, monkeypatch):
        _reset_gate_windows()
        PSM._M416_ASYNC_WARNED_REASONS.discard("override_off")
        _set_new_flags(monkeypatch, async_on=True, override=False)
        main_id = threading.get_ident()
        calls = []

        def fake_llm(content, user_name):
            calls.append((threading.get_ident(), content))
            return _llm_ok()

        s = _bare_sem(local_intent="知识查询", local_conf=0.20)
        s._call_llm_for_semantics = fake_llm
        try:
            _r, p, _dt = _run_handler(s, cid="cid_t10a")
            assert calls and calls[0][0] == main_id, "强制同步必须走 handler 线程"
            assert p.get("llm_gate_reason") != "shadow_async_pending"
            assert len([m for m in s.logs if "忽略异步" in m]) == 1, s.logs
            _r2, p2, _dt2 = _run_handler(s, cid="cid_t10b")
            assert len(calls) >= 2 and calls[1][0] == main_id
            assert p2.get("llm_gate_reason") != "shadow_async_pending"
            assert len([m for m in s.logs if "忽略异步" in m]) == 1, "WARNING 只应一次"
        finally:
            s._m416_shutdown()

    def test_t11_consume_mode_forces_sync_applied_unchanged(self, monkeypatch):
        _reset_gate_windows()
        PSM._M416_ASYNC_WARNED_REASONS.discard("consume")
        _set_new_flags(monkeypatch, async_on=True, consume=True)
        monkeypatch.setattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR", True, raising=False)
        monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_PCT", 100, raising=False)
        monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_SALT", "m49416t11", raising=False)
        main_id = threading.get_ident()
        calls = []

        def fake_llm(content, user_name):
            calls.append(threading.get_ident())
            return _llm_ok(intent="概念解释", conf=0.9, method="cognitive_compute",
                           paths=["/综合"])

        s = _bare_sem(local_intent="知识查询", local_method="knowledge_retrieve",
                      local_paths=["/知识"], local_conf=0.20)
        s._call_llm_for_semantics = fake_llm
        try:
            r, p, _dt = _run_handler(s, cid="cid_t11")
            assert calls == [main_id], "消费模式必须强制同步"
            assert p.get("proposal_consume_gate") == "applied", p
            assert p.get("intent_type") == "概念解释"
            assert p.get("suggested_method") == "cognitive_compute"
            assert p.get("knowledge_paths") == ["/综合"]
            assert p.get("llm_applied") is True
            assert (p.get("llm_proposal") or {}).get("applied") is True
            assert r.get("intent_type") == "概念解释"
            assert any("忽略异步" in m for m in s.logs), s.logs
        finally:
            s._m416_shutdown()

    def test_t14_tls_prompt_version_and_shadow_model_quality(self):
        from organs.body.PulseLung import PulseLung
        _reset_gate_windows()
        lung = PulseLung.__new__(PulseLung)
        lung._log = lambda *a, **k: None
        lung._channels_config = lambda: {"enabled": True}
        lung._m49_tls = threading.local()
        lung._m44_tls = threading.local()
        lung._current_task_is_background = False
        lung._current_call_is_background = False
        lung._model_quality = {}
        lung._model_quality_lock = threading.Lock()
        lung._model_quality_window = 10
        seen = []
        lock = threading.Lock()
        barrier = threading.Barrier(3)

        def fake_channels(prompt, model, enable_thinking=False,
                          caller="unknown", origin=None, prompt_version="",
                          *, is_background=None):
            with lock:
                seen.append((threading.get_ident(), prompt_version, is_background))
            return '{"intent":"知识查询","method":"rule_reason","paths":["/知识"],"confidence":0.8}'

        lung._call_via_channels = fake_channels

        def t_sem():
            barrier.wait(timeout=2.0)
            lung.analyze_semantics("语义测试")

        def t_chat():
            barrier.wait(timeout=2.0)
            lung._m44_set_prompt_version("lung.chat.v2")
            lung._call_remote_api("聊天测试", "m1")

        ts1 = threading.Thread(target=t_sem)
        ts2 = threading.Thread(target=t_sem)
        tc = threading.Thread(target=t_chat)
        ts1.start(); ts2.start(); tc.start()
        ts1.join(timeout=3.0); ts2.join(timeout=3.0); tc.join(timeout=3.0)
        versions = [v for _tid, v, _bg in seen]
        assert versions.count("lung.semantic.v1") == 2, seen
        assert versions.count("lung.chat.v2") == 1, seen
        for _tid, ver, bg in seen:
            if ver == "lung.semantic.v1":
                assert bg is True, "analyze_semantics 必须显式后台=True"
        # 实例属性兼容兜底（既有 m44 测试语义）
        seen.clear()
        lung._m44_prompt_version = "lung.chat.legacy"
        lung._call_remote_api("兜底", "m1")
        assert seen and seen[-1][1] == "lung.chat.legacy"
        assert getattr(lung, "_m44_prompt_version", "") == ""
        # T5 方案 a：影子标记调用不改变 _model_quality
        from organs.body.PulseLung import _m416_shadow_set
        _m416_shadow_set(True)
        try:
            lung._record_model_result("m-shadow", True)
            assert "m-shadow" not in lung._model_quality
            assert lung._get_model_health("m-shadow") == 1.0
        finally:
            _m416_shadow_set(False)
        lung._record_model_result("m-shadow", True)
        assert lung._model_quality.get("m-shadow", {}).get("success") == 1

    def test_t17_async_trace_keyset_equals_sync_side_independent(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        # ★493.416补正 B1：分段计时落盘到临时目录（不写生产 data/monitor）
        monkeypatch.setenv("PULSE_DIALOG_LATENCY_DIR", str(tmp_path))
        monkeypatch.setattr(config, "ENABLE_M486_DIALOG_TRACE", True, raising=False)
        _reset_gate_windows()
        from nucleus import dialogue_process_trace as tr
        from nucleus import dialog_latency_trace as dlt

        def _stage_rows(cid):
            _p = dlt.out_path()
            if not os.path.isfile(_p):
                return []
            _out = []
            with open(_p, encoding="utf-8") as _f:
                for _ln in _f:
                    _s = _ln.strip()
                    if not _s:
                        continue
                    _o = json.loads(_s)
                    if (_o.get("cid") == cid
                            and _o.get("event") == "semantic_classify_stage"):
                        _out.append(_o)
            return _out

        def _assert_three_stage(cid):
            rows = _stage_rows(cid)
            assert len(rows) == 3, rows
            assert [r.get("phase") for r in rows] == [
                "local_done_ms", "llm_done_ms", "emit_done_ms"], rows
            for r in rows:
                assert r.get("layer") == "L2"
                assert r.get("node") == "PulseSemanticComprehension"
                assert float(r.get("elapsed_ms", -1)) >= 0.0
            _els = [float(r["elapsed_ms"]) for r in rows]
            assert _els[0] <= _els[1] <= _els[2], _els
            return rows

        def _rec(p):
            return {
                "ts": time.time(), "correlation_id": p.get("correlation_id"),
                "user_question": "测试问题", "intent_type": p.get("intent_type"),
                "intent_confidence": p.get("confidence"),
                "suggested_method": p.get("suggested_method"),
                "knowledge_paths": p.get("knowledge_paths"),
                "llm_used": p.get("llm_used"),
                "llm_gate_reason": p.get("llm_gate_reason"),
                "llm_shadow_intent": p.get("llm_shadow_intent"),
                "reject_shadow": p.get("reject_shadow"),
                "reject_reasons": p.get("reject_reasons"),
                "qica_intent_raw_before_llm": p.get("qica_intent_raw_before_llm"),
                "llm_proposal": p.get("llm_proposal"),
                "llm_applied": p.get("llm_applied"),
                "llm_reject_reason": p.get("llm_reject_reason"),
            }

        _set_new_flags(monkeypatch, async_on=False)
        s_sync = _bare_sem(local_intent="知识查询", local_conf=0.20, llm=_llm_ok())
        try:
            _r, p_sync, _dt = _run_handler(s_sync, cid="cid_t17_sync")
            assert _side_rows() == []
            _assert_three_stage("cid_t17_sync")
        finally:
            s_sync._m416_shutdown()
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=True)
        s_async = _bare_sem(local_intent="知识查询", local_conf=0.20, llm=_llm_ok())

        def _slow_worker_llm(content, user_name):
            time.sleep(0.3)
            return _llm_ok()

        s_async._call_llm_for_semantics = _slow_worker_llm
        try:
            _r, p_async, _dt_async = _run_handler(s_async, cid="cid_t17_async")
            assert _dt_async < 0.25, f"异步 handler 不应等 worker: {_dt_async:.3f}s"
            assert _wait_until(lambda: any(
                x.get("correlation_id") == "cid_t17_async" for x in _side_rows()), 2.0)
            _stage_async = _assert_three_stage("cid_t17_async")
            assert float(_stage_async[1]["elapsed_ms"]) < 150.0, _stage_async
        finally:
            s_async._m416_shutdown()
        assert set(p_sync.keys()) == set(p_async.keys()), "主链 emit 键集合不得增删"
        keys_sync = set(tr._sanitize(_rec(p_sync)).keys())
        keys_async = set(tr._sanitize(_rec(p_async)).keys())
        assert keys_sync == keys_async, "主 trace _sanitize 键集合不得新增"
        assert tr.shadow_async_path() != tr.out_path(), "旁路必须是独立文件"
        side_rows = _side_rows()
        assert [x for x in side_rows if x.get("correlation_id") == "cid_t17_sync"] == []
        assert any(x.get("correlation_id") == "cid_t17_async" for x in side_rows)
        # 开关 False：不得落 semantic_classify_stage 行
        monkeypatch.setattr(config, "ENABLE_M486_DIALOG_TRACE", False, raising=False)
        _reset_gate_windows()
        _set_new_flags(monkeypatch, async_on=False)
        s_off = _bare_sem(local_intent="知识查询", local_conf=0.20, llm=_llm_ok())
        try:
            _r_off, _p_off, _dt_off = _run_handler(s_off, cid="cid_t17_off")
            assert _stage_rows("cid_t17_off") == []
        finally:
            s_off._m416_shutdown()

    def test_t18_side_schema_whitelist_truncate_read_and_sweep(self, tmp_path, monkeypatch):
        monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
        from nucleus import dialogue_process_trace as tr
        entry = {
            "ts": time.time(),
            "correlation_id": "cid_t18",
            "state": "done",
            "elapsed_ms": 12.3,
            "deadline_s": 8.0,
            "local_intent": "L" * 100,
            "local_conf": 0.2,
            "llm_intent": "I" * 100,
            "llm_conf": 0.9,
            "llm_method": "M" * 100,
            "llm_paths": [("/p" + "x" * 500)] * 5,
            "gate_ok": True,
            "gate_why": "ok" * 100,
            "applied": True,
            "reject_reason": "R" * 200,
            "proposal_digest": "d" * 200,
            "provider": "provider" * 20,
            "model": "m" * 100,
            "prompt_version": "v" * 100,
            "content_sha1_12": "s" * 100,
            "content_len": 500,
            "user_question": "绝密原文" * 100,
            "llm_proposal": {"full": "object"},
            "content": "content" * 100,
        }
        assert tr.shadow_async_append(entry) is True
        rows = _side_rows()
        assert len(rows) == 1, rows
        row = rows[0]
        assert set(row.keys()) <= set(tr._SHADOW_ASYNC_ALLOWED_FIELDS)
        for _bad in ("user_question", "llm_proposal", "content"):
            assert _bad not in row
        assert row.get("applied") is False
        assert len(row.get("llm_paths") or []) <= 3
        assert all(len(x) <= 160 for x in row.get("llm_paths") or [])
        assert len(row.get("local_intent") or "") <= 40
        assert len(row.get("llm_intent") or "") <= 40
        assert len(row.get("llm_method") or "") <= 40
        assert len(row.get("gate_why") or "") <= 32
        assert len(row.get("reject_reason") or "") <= 64
        assert len(row.get("proposal_digest") or "") <= 64
        assert len(row.get("provider") or "") <= 64
        assert len(row.get("model") or "") <= 64
        assert len(row.get("prompt_version") or "") <= 64
        assert len(row.get("content_sha1_12") or "") <= 12
        assert row.get("content_len") == 500
        assert row.get("schema_version") == 1
        raw_path = tr._shadow_async_path(entry["ts"])
        raw_lines = open(raw_path, encoding="utf-8").read().splitlines()
        assert len(raw_lines) == 1
        assert json.loads(raw_lines[0]).get("correlation_id") == "cid_t18"
        assert "绝密原文" not in raw_lines[0]
        assert "contentcontent" not in raw_lines[0]
        # 坏行跳过
        with open(raw_path, "a", encoding="utf-8", newline="\n") as f:
            f.write("{bad json line\n")
        assert len(_side_rows()) == 1
        # sweep_old 能识别旁路前缀（与主 trace 同口径清理）
        old_ts = time.time() - 40 * 86400
        assert tr.shadow_async_append({
            "ts": old_ts, "correlation_id": "cid_old", "state": "done"}) is True
        old_path = tr._shadow_async_path(old_ts)
        assert os.path.isfile(old_path)
        _sw = tr.sweep_old(days=30)
        assert not os.path.exists(old_path), _sw
        assert any(x.get("name") == os.path.basename(old_path)
                   for x in _sw.get("files", [])), _sw
