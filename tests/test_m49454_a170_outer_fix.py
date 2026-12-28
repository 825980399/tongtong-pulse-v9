# -*- coding: utf-8 -*-
"""493.454 A170-P5/P6/P7：搜索终态回告 / 器官数口径统一 / 沙箱 UTF-8 同 cid（默认关）。"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import organ_assembler as OA
from nucleus.const import ControllerEvent, InferenceEvent, MouthEvent
from nucleus.self_index import fastpath as FP
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.motor.PulseCodeSandbox import PulseCodeSandbox


def _a189_confirm_token(code: str) -> str:
    from nucleus.security.execution_confirmation import issue_local_confirmation
    return issue_local_confirmation(code, channel="local_cli", interactive=True) or ""
from organs.motor.PulseController import PulseController
from organs.motor.PulseMouth import PulseMouth
from nucleus.a170_guards import (
    M49454_SEARCH_FAIL_NOTICE, runtime_registered_organ_count,
)


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    return iw


class _Ctx:
    def __init__(self, q, cid="cid-454"):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = cid
        self.payload = {}


def _set_report(n):
    OA._LAST_VALIDATE_REPORT = {"organ_count": n} if n is not None else None


def test_t01_switches_defaults():
    for _s in ("ENABLE_M49454_SEARCH_FINAL_NOTICE", "ENABLE_M49454_ORGAN_COUNT_UNIFY",
               "ENABLE_M49454_SANDBOX_UTF8_REPLY"):
        assert getattr(config, _s) is True


def test_t02_explicit_search_payload_off_and_on():
    iw = _iw()
    q = "帮我查一下郑州天气"
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = False
    r0 = iw._ir_try_explicit_search(_Ctx(q, "cid-454-off"))
    open0 = [pl for et, pl, _ in iw.emits if et == "controller.open_url"][-1]
    assert r0["status"] == "explicit_search"
    assert "search_correlation_id" not in open0 and "_m49454_search_final" not in open0
    iw.emits.clear()
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    try:
        r1 = iw._ir_try_explicit_search(_Ctx(q, "cid-454-on"))
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = False
    open1 = [pl for et, pl, _ in iw.emits if et == "controller.open_url"][-1]
    assert r1["status"] == "explicit_search" and "正在搜索" in r1["answer"]
    assert open1["search_correlation_id"] == "cid-454-on"
    assert open1["_m49454_search_final"] is True
    assert open1["user_name"] == "小林"


def test_t03_search_final_notice_failure_same_cid_once():
    iw = _iw()
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    try:
        payload = {"status": "final", "search_correlation_id": "cid-fail",
                   "search_topic": "郑州天气", "result_status": "blocked",
                   "articles_found": 0, "total_chars": 0, "user_name": "小林"}
        r1 = iw._handle_search_stage_feedback(payload)
        r2 = iw._handle_search_stage_feedback(payload)
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = False
    assert r1["status"] == "search_final_emitted" and r1["ok"] is False
    assert r2["status"] == "search_final_dup"
    results = [pl for et, pl, _ in iw.emits if et == InferenceEvent.RESULT]
    assert len(results) == 1
    assert results[0]["answer"] == M49454_SEARCH_FAIL_NOTICE
    assert results[0]["correlation_id"] == "cid-fail"
    assert results[0]["method"] == "search_final_notice"


def test_t04_search_final_notice_success_no_duplicate_fail():
    iw = _iw()
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    try:
        payload = {"status": "final", "search_correlation_id": "cid-ok",
                   "search_topic": "科技新闻", "result_status": "deep_search_completed",
                   "articles_found": 2, "total_chars": 300, "user_name": "小林"}
        r = iw._handle_search_stage_feedback(payload)
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = False
    assert r["status"] == "search_final_emitted" and r["ok"] is True
    results = [pl for et, pl, _ in iw.emits if et == InferenceEvent.RESULT]
    assert len(results) == 1
    assert results[0]["answer"] != M49454_SEARCH_FAIL_NOTICE
    assert "找到 2 条" in results[0]["answer"] and results[0]["correlation_id"] == "cid-ok"


def test_t05_search_final_notice_switch_off_ignored():
    iw = _iw()
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = False
    try:
        r = iw._handle_search_stage_feedback({
            "status": "final", "search_correlation_id": "cid-x",
            "result_status": "blocked", "articles_found": 0})
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    assert r["status"] == "search_final_ignored"
    assert not iw.emits


def test_t06_controller_emits_final_stage_for_flagged_open_url():
    pc = PulseController.__new__(PulseController)
    pc.is_running = True
    pc.emits = []
    pc._emit = lambda et, payload=None, **k: pc.emits.append((et, dict(payload or {}), k))
    pc._on_open_url = lambda payload: {"status": "fallback", "reason": "SSRF 拦截"}
    res = pc.on_pulse({"event_type": ControllerEvent.OPEN_URL, "payload": {
        "url": "https://lite.duckduckgo.com/lite/?q=x", "reason": "用户明确要求搜索: x",
        "search_topic": "x", "deep_search": True, "search_intent": "user_explicit",
        "search_correlation_id": "cid-ctl", "user_name": "小林",
        "_m49454_search_final": True,
    }})
    assert res["status"] == "fallback"
    finals = [pl for et, pl, _ in pc.emits
              if et == ControllerEvent.SEARCH_STAGE_COMPLETED and pl.get("status") == "final"]
    assert len(finals) == 1
    assert finals[0]["search_correlation_id"] == "cid-ctl"
    assert finals[0]["result_status"] == "fallback"


def test_t07_organ_count_unify_three_paths_same_source():
    old = OA._LAST_VALIDATE_REPORT
    _set_report(56)
    config.ENABLE_M49454_ORGAN_COUNT_UNIFY = True
    try:
        assert runtime_registered_organ_count() == 56
        organs = [{"name": f"O{i}", "is_core": i < 2, "is_brain_organ": i < 10}
                  for i in range(57)]
        fast = FP._answer_organ_count(organs)
        status = FP._organ_status_text({"organs": {
            "declared": 56, "running": 67, "fused": 0, "recovering": 0, "stopped": 0}})
        iw = _iw()
        iw._get_self_inspector = lambda: SimpleNamespace(get_system_summary=lambda: {
            "system_name": "曈曈", "system_version": "v9.5", "organ_count": 71})
        snap = iw._generate_self_awareness_snapshot()
        meta_text = iw._execute_meta_cognitive_report("你现在跑的是哪个版本？") or ""
    finally:
        config.ENABLE_M49454_ORGAN_COUNT_UNIFY = False
        OA._LAST_VALIDATE_REPORT = old
    assert "已注册器官 56 个" in fast and "57" not in fast
    assert "已注册器官 56 个" in status and "器官数 56" not in status
    assert snap["identity"]["organ_count"] == 56
    assert "已注册器官 56 个" in str(snap.get("registered_organs"))
    assert "已注册器官 56 个" in meta_text and "56" in meta_text
    assert "organ_count=" not in meta_text and "identity:" not in meta_text
    assert "71" not in meta_text


def test_t08_organ_count_off_keeps_old_values():
    old = OA._LAST_VALIDATE_REPORT
    _set_report(56)
    config.ENABLE_M49454_ORGAN_COUNT_UNIFY = False
    try:
        organs = [{"name": f"O{i}", "is_core": False, "is_brain_organ": False}
                  for i in range(57)]
        fast = FP._answer_organ_count(organs)
        status = FP._organ_status_text({"organs": {
            "declared": 56, "running": 67, "fused": 0, "recovering": 0, "stopped": 0}})
    finally:
        OA._LAST_VALIDATE_REPORT = old
        config.ENABLE_M49454_ORGAN_COUNT_UNIFY = True
    assert "我目前有 57 个已注册器官" in fast
    assert "器官数 56" in status and "已注册器官 56 个" not in status


def test_t09_sandbox_utf8_and_cid_on():
    sb = PulseCodeSandbox()
    sb.is_running = True
    sb._log = lambda *a, **k: None
    config.ENABLE_M49454_SANDBOX_UTF8_REPLY = True
    _tok_hello = _a189_confirm_token("print('你好')")
    try:
        res = sb.on_pulse({"event_type": "motor.execute", "payload": {
            "code": "print('你好')", "language": "python",
            "user_name": "小林", "task_id": "ctx_code_cid-454-code_0",
            "confirm_token": _tok_hello,
        }})
    finally:
        config.ENABLE_M49454_SANDBOX_UTF8_REPLY = False
    assert res["success"] is True
    assert "你好" in res["output"]
    assert res.get("correlation_id") == "cid-454-code"


def test_t10_sandbox_off_no_cid_and_utf8_flag_absent():
    sb = PulseCodeSandbox()
    sb.is_running = True
    sb._log = lambda *a, **k: None
    config.ENABLE_M49454_SANDBOX_UTF8_REPLY = False
    _tok_sum = _a189_confirm_token("print(1+1)")
    try:
        res = sb.on_pulse({"event_type": "motor.execute", "payload": {
            "code": "print(1+1)", "language": "python",
            "user_name": "小林", "task_id": "ctx_code_cid-off_0",
            "confirm_token": _tok_sum,
        }})
    finally:
        config.ENABLE_M49454_SANDBOX_UTF8_REPLY = True
    assert res["success"] is True and "2" in res["output"]
    assert "correlation_id" not in res


def test_t11_mouth_code_result_reply_cid_on_and_off():
    m = PulseMouth(organ_name="嘴巴")
    m.emits = []
    m.logs = []
    m._log = lambda lvl, msg, *a, **k: m.logs.append(str(msg))
    m._emit = lambda et, payload=None, **k: m.emits.append((et, dict(payload or {}), k))
    payload = {"success": True, "output": "你好", "execution_time_ms": 5,
               "user_name": "小林", "task_id": "t", "correlation_id": "cid-454-reply"}
    config.ENABLE_M49454_SANDBOX_UTF8_REPLY = True
    try:
        m._on_code_result(payload)
    finally:
        config.ENABLE_M49454_SANDBOX_UTF8_REPLY = False
    repl0 = [pl for et, pl, _ in m.emits if et == MouthEvent.REPLY][-1]
    assert "你好" in repl0["content"] and repl0.get("correlation_id") == "cid-454-reply"
    m.emits.clear()
    config.ENABLE_M49454_SANDBOX_UTF8_REPLY = False
    try:
        m._on_code_result(payload)
    finally:
        config.ENABLE_M49454_SANDBOX_UTF8_REPLY = True
    repl1 = [pl for et, pl, _ in m.emits if et == MouthEvent.REPLY][-1]
    assert "correlation_id" not in repl1


def test_t12_search_shadow_branch_final_success_and_dup():
    iw = _iw()
    iw._m49440_search_frame_goal = lambda *a, **k: "external_search"
    iw._m49437_action_observe = lambda ctx, payload: {
        "status": "ok", "evidence": [{"id": "e1", "summary": "郑州天气晴"}]}
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    try:
        ctx = _Ctx("帮我查一下郑州天气", "cid-shadow-ok")
        r = iw._m456_request_core(ctx, {})
        # 同 cid 重复 final 只回一次
        iw._m49454_handle_search_final({
            "status": "final", "search_correlation_id": "cid-shadow-ok",
            "result_status": "completed", "articles_found": 1})
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    assert r["status"] == "search_action_shadow"
    results = [pl for et, pl, _ in iw.emits if et == InferenceEvent.RESULT]
    methods = [x.get("method") for x in results]
    assert "search_action_shadow" in methods and "search_final_notice" in methods
    finals = [x for x in results if x.get("method") == "search_final_notice"]
    assert len(finals) == 1
    assert finals[0]["correlation_id"] == "cid-shadow-ok"
    assert "找到 1 条" in finals[0]["answer"]


def test_t13_search_shadow_branch_final_failure_and_off_old():
    iw = _iw()
    iw._m49440_search_frame_goal = lambda *a, **k: "external_search"
    iw._m49437_action_observe = lambda ctx, payload: {
        "status": "truthful_gap", "evidence": []}
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    try:
        ctx = _Ctx("帮我查一下郑州天气", "cid-shadow-fail")
        r = iw._m456_request_core(ctx, {})
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    assert r["status"] == "search_action_shadow"
    finals = [pl for et, pl, _ in iw.emits
              if et == InferenceEvent.RESULT and pl.get("method") == "search_final_notice"]
    assert len(finals) == 1
    assert finals[0]["answer"] == M49454_SEARCH_FAIL_NOTICE
    assert finals[0]["correlation_id"] == "cid-shadow-fail"
    # 关态：只回旧占位，无 final 追加
    iw2 = _iw()
    iw2._m49440_search_frame_goal = lambda *a, **k: "external_search"
    iw2._m49437_action_observe = lambda ctx, payload: {"status": "ok", "evidence": [{"id": "e"}]}
    config.ENABLE_M49454_SEARCH_FINAL_NOTICE = False
    try:
        r2 = iw2._m456_request_core(_Ctx("帮我查一下郑州天气", "cid-shadow-off"), {})
    finally:
        config.ENABLE_M49454_SEARCH_FINAL_NOTICE = True
    assert r2["status"] == "search_action_shadow"
    methods2 = [pl.get("method") for et, pl, _ in iw2.emits if et == InferenceEvent.RESULT]
    assert methods2 == ["search_action_shadow"]
