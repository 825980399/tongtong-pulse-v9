# -*- coding: utf-8 -*-
"""493.483 A203-P0 真相地基一：测试身份隔离 / 反假绿验证 / Q9 日志口径 必测 T1–T14。

全部用例只在 pytest tmp / 内存 fake 运行，不启动真实 Web/pulse，不写生产 data/logs。
"""
from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import config

WC = importlib.import_module("functions.web_chat")
CS_MOD = importlib.import_module("functions.chat.chat_service")
SA_MOD = importlib.import_module("organs.identity.PulseSelfAwareness")
TG_MOD = importlib.import_module("nucleus.evolution.TestGenerator")
SP_MOD = importlib.import_module("nucleus.evolution.subproc_verify_pool")
AE_MOD = importlib.import_module("nucleus.self_index.action_executor")
RFL_MOD = importlib.import_module("nucleus.reasoning.ReasoningFeedbackLoop")
IW_MOD = importlib.import_module("organs.brain.PulseInnerWorld")
SUP_MOD = importlib.import_module("organs.brain.pulse_inner_world_support")
OL_MOD = importlib.import_module("nucleus.self_index.offline_local")

ChatService = CS_MOD.ChatService
TGClass = TG_MOD.TestGenerator
ReasoningFeedbackLoop = RFL_MOD.ReasoningFeedbackLoop
PulseInnerWorld = IW_MOD.PulseInnerWorld
PulseInnerWorldSupportMixin = SUP_MOD.PulseInnerWorldSupportMixin


def _set_switches(monkeypatch, **kw):
    for _k, _v in kw.items():
        monkeypatch.setattr(config, _k, _v, raising=False)


def test_t1_config_defaults():
    for _n in ("M49482_TEST_PRESENCE_ISOLATED", "M49482_PRESENCE_SCOPE_GUARD",
               "M49482_MESSAGE_IDENTITY_CONTEXT", "M49482_ANTI_GREEN",
               "M49482_RFL_LOG_TOPRATE"):
        assert getattr(config, _n) is False, _n
    assert config.M49478_D13_SHADOW is True
    for _n in ("M49478_CLARIFY_FOLLOWUP_GUARD", "M49478_CONCEPT_FRAGMENT_GUARD",
               "M49478_SELF_STATUS_REAL", "M49478_VERSION_HEAD_DIRECT"):
        assert getattr(config, _n) is False
    assert config.M49480_PASS2_MODULE_SIG is False
    assert config.M49480_CALL_GRAPH_SINGLE_FLIGHT is False
    assert config.M49480_CALL_GRAPH_RESULT_TTL_SEC == 0
    assert config.M49480_STRUCT_CHANGE_DIRTY_ONLY is False
    assert config.M49480_CACHE_BYTES_OBSERVE is False
    assert config.M49480_DUMP_HEALTH_SPLIT_OBSERVE is False
    assert config.M49480_SAMPLES_COMPACT is False
    assert config.ENABLE_M458_HANDLER_LIVE is False
    assert config.M458_HANDLER_LIVE_PCT == 0
    assert config.ENABLE_M49468_ENGINE_CANCEL is False


# ------------------------------------------------------------------ WP1 fakes
class _FakeCore:
    def __init__(self):
        self.emitted = []

    def emit(self, **kw):
        _p = {"pulse_id": "p%d" % (len(self.emitted) + 1)}
        _p.update(kw)
        self.emitted.append(_p)
        return _p


class _FakeField:
    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)
        return True

    def get_current(self, key):
        return None


class _FakeServer:
    def __init__(self):
        self.pulse_core = _FakeCore()
        self.info_field = _FakeField()
        self._m286_last_presence_ts = 0.0
        self._m286_last_presence_user = ""


def _web_send(monkeypatch, payload):
    monkeypatch.setattr(WC, "push_user_message", lambda *a, **k: None)
    monkeypatch.setattr(WC, "_m420_print_input", lambda *a, **k: None)
    suh = importlib.import_module("nucleus.session_user_history")
    monkeypatch.setattr(suh, "record_user_message", lambda *a, **k: False)
    _srv = _FakeServer()
    _h = WC.WebChatHandler.__new__(WC.WebChatHandler)
    _body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    _h.headers = {"Content-Length": str(len(_body))}
    _h.rfile = io.BytesIO(_body)
    _h.wfile = io.BytesIO()
    _h.client_address = ("127.0.0.1", 50000)
    _h.server = _srv
    _h.send_response = lambda *a, **k: None
    _h.send_header = lambda *a, **k: None
    _h.end_headers = lambda *a, **k: None
    _h._handle_send()
    return _srv


def _mk_sa():
    sa = SA_MOD.PulseSelfAwareness.__new__(SA_MOD.PulseSelfAwareness)
    sa._active_user = "旧用户"
    sa._last_activity_time = 0.0
    sa._user_activity_log = {"旧用户": [1.0]}
    sa.events = []
    sa.get_reply_guidance = lambda u: {
        "relationship_type": "stranger", "composite_closeness": 0.1}
    sa._emit = lambda et, payload=None, **k: sa.events.append(
        (et, dict(payload or {})))
    return sa


def _mk_cs(current="小林"):
    cs = ChatService.__new__(ChatService)
    cs._current_user_name = current
    cs._logger = None
    cs.info_field = None
    cs.pulse_core = None
    cs._reset_silence_timer = lambda: None
    cs._log = lambda *a, **k: None
    return cs


class _SupportStub(PulseInnerWorldSupportMixin):
    def __init__(self):
        self.logs = []
        self.node_pool = None
        self.info_field = None
        self.self_awareness = None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None

    def _log(self, level, msg, *a, **k):
        self.logs.append(str(msg))

    def _get_current_emotion(self):
        return "平静"


def _rule_answer(question, user_name, guidance=None):
    _old_act = OL_MOD.offline_active
    _old_tpl = OL_MOD.local_basic_template
    OL_MOD.offline_active = lambda: False
    OL_MOD.local_basic_template = lambda q: (None, 0.0)
    try:
        return _SupportStub()._rule_reason(question, user_name, guidance)
    finally:
        OL_MOD.offline_active = _old_act
        OL_MOD.local_basic_template = _old_tpl


def _mk_iw_for_ctx():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.self_awareness = None
    iw._m49452_cid_sessions = {}
    iw._get_guidance_async = lambda u: None
    iw._build_memory_context = lambda *a, **k: ""
    iw._assess_question_complexity = lambda q: 0.1
    iw._get_emotion_reasoning_modulation = lambda: 0.0
    iw._capture_meta_state = lambda: {}
    return iw


def _mk_chat_full(current="测试"):
    cs = ChatService.__new__(ChatService)
    cs._thinking_lock = threading.Lock()
    cs._thinking_tasks = {}
    cs._current_user_name = current
    cs.info_field = _FakeField()
    cs.pulse_core = _FakeCore()
    cs._short_term_memory = {}
    cs._max_memory_per_user = 20
    cs._silence_timer = None
    cs._silence_level = 0
    cs._silence_intervals = [600, 1200, 1800, 3600, 7200]
    cs._running = False
    cs._crisis_referral_count = 0
    cs._dlg_seq = 0
    cs._logger = None
    cs._log = lambda *a, **k: None
    cs._reset_silence_timer = lambda: None
    cs._m169_crisis_guard = lambda text, correlation_id="": False
    cs._on_silence_timeout = lambda: None
    return cs


def test_t2_wp1_off_old_chain_reproduces_test_identity_pollution(monkeypatch):
    _set_switches(monkeypatch, M49482_TEST_PRESENCE_ISOLATED=False,
                  M49482_PRESENCE_SCOPE_GUARD=False,
                  M49482_MESSAGE_IDENTITY_CONTEXT=False)
    srv = _web_send(monkeypatch, {"message": "你好", "is_test": True,
                                  "actor_role": "owner"})
    _pres = [p for p in srv.info_field.published
             if p.get("event_type") == "chat.user_presence_detected"]
    assert len(_pres) == 1, srv.info_field.published
    _pp = _pres[0]["payload"]
    assert set(_pp.keys()) == {"user_name", "detection_type"}, _pp
    assert _pp["user_name"] == "测试"
    assert srv._m286_last_presence_user == "测试"

    sa = _mk_sa()
    res = sa._on_user_presence(_pp)
    assert res["status"] == "user_present" and res["user_name"] == "测试"
    assert sa._active_user == "测试"
    assert "测试" in sa._user_activity_log
    assert len(sa.events) == 1
    _sw = sa.events[0][1]
    assert set(_sw.keys()) == {"previous_user", "current_user", "sensor_type",
                               "confidence", "guidance"}, _sw
    assert _sw["current_user"] == "测试"

    cs = _mk_cs("小林")
    cs._on_global_event({"event_type": "persona.switched", "payload": _sw})
    assert cs._current_user_name == "测试"


def test_t3_s01_test_presence_isolated_and_real_still_emits(monkeypatch):
    _set_switches(monkeypatch, M49482_TEST_PRESENCE_ISOLATED=True,
                  M49482_PRESENCE_SCOPE_GUARD=False,
                  M49482_MESSAGE_IDENTITY_CONTEXT=False)
    srv = _web_send(monkeypatch, {"message": "你好", "is_test": True,
                                  "actor_role": "owner"})
    _pres = [p for p in srv.info_field.published
             if p.get("event_type") == "chat.user_presence_detected"]
    assert _pres == []
    assert srv._m286_last_presence_ts == 0.0
    assert srv._m286_last_presence_user == ""
    cs = _mk_cs("小林")
    assert cs._current_user_name == "小林"
    ans = _rule_answer("我是谁", cs._current_user_name)
    assert "小林" in ans and "你是测试" not in ans

    srv2 = _web_send(monkeypatch, {"message": "你好", "is_test": False,
                                   "actor_role": "owner"})
    _pres2 = [p for p in srv2.info_field.published
              if p.get("event_type") == "chat.user_presence_detected"]
    assert len(_pres2) == 1, srv2.info_field.published
    assert _pres2[0]["payload"]["user_name"] != "测试"


def test_t4_s02_scope_guard_blocks_test_events_allows_real(monkeypatch):
    _set_switches(monkeypatch, M49482_PRESENCE_SCOPE_GUARD=True,
                  M49482_TEST_PRESENCE_ISOLATED=False,
                  M49482_MESSAGE_IDENTITY_CONTEXT=False)
    sa = _mk_sa()
    r = sa._on_user_presence({"user_name": "测试", "is_test": True,
                              "actor_role": "owner", "session_id": "s"})
    assert r["status"] == "ignored_test_presence"
    assert sa._active_user == "旧用户"
    assert sa._user_activity_log == {"旧用户": [1.0]}
    assert sa.events == []

    cs = _mk_cs("小林")
    cs._on_global_event({"event_type": "persona.switched",
                         "payload": {"current_user": "测试", "is_test": True}})
    assert cs._current_user_name == "小林"
    cs._on_global_event({"event_type": "chat.user_presence_detected",
                         "payload": {"user_name": "测试", "is_test": True}})
    assert cs._current_user_name == "小林"

    r2 = sa._on_user_presence({"user_name": "小林", "is_test": False,
                               "actor_role": "owner", "session_id": "s-real"})
    assert r2["status"] == "user_present" and sa._active_user == "小林"
    assert len(sa.events) == 1
    _sw = sa.events[0][1]
    assert _sw["current_user"] == "小林" and _sw["is_test"] is False
    assert _sw["actor_role"] == "owner" and _sw["session_id"] == "s-real"
    cs2 = _mk_cs("访客")
    cs2._on_global_event({"event_type": "persona.switched", "payload": _sw})
    assert cs2._current_user_name == "小林"
    cs2._on_global_event({"event_type": "chat.user_presence_detected",
                          "payload": {"user_name": "小林", "is_test": False,
                                      "actor_role": "owner", "session_id": "s2"}})
    assert cs2._current_user_name == "小林"

    srv = _web_send(monkeypatch, {"message": "hi", "is_test": True,
                                  "actor_role": "owner", "session_id": "sess-9"})
    _pr = [p for p in srv.info_field.published
           if p.get("event_type") == "chat.user_presence_detected"]
    assert len(_pr) == 1
    _pl = _pr[0]["payload"]
    assert _pl.get("is_test") is True
    assert _pl.get("actor_role") == "owner"
    assert _pl.get("session_id") == "sess-9"
    srv_real = _web_send(monkeypatch, {"message": "hi", "is_test": False,
                                       "actor_role": "owner", "session_id": "sess-r"})
    _pr2 = [p for p in srv_real.info_field.published
            if p.get("event_type") == "chat.user_presence_detected"]
    assert len(_pr2) == 1
    assert _pr2[0]["payload"].get("is_test") is False
    assert _pr2[0]["payload"].get("session_id") == "sess-r"


def test_t5_s03_message_identity_context_overrides_polluted_global(monkeypatch):
    _set_switches(monkeypatch, M49482_MESSAGE_IDENTITY_CONTEXT=True,
                  M49482_TEST_PRESENCE_ISOLATED=False,
                  M49482_PRESENCE_SCOPE_GUARD=False)
    monkeypatch.setattr(config, "PULSE_DEFAULT_USER", "小林", raising=False)
    dlt = importlib.import_module("nucleus.dialog_latency_trace")
    monkeypatch.setattr(dlt, "record", lambda *a, **k: None)
    cs = _mk_chat_full("测试")
    cs._process_message("你好")
    assert cs.pulse_core.emitted, "没有发出 ChatEvent.MESSAGE"
    _pl = cs.pulse_core.emitted[-1]["payload"]
    assert _pl["user_name"] == "小林", _pl
    assert _pl["actor_role"] == "owner"
    assert _pl["is_test"] is False
    assert _pl.get("session_id"), _pl
    assert "测试" not in str(_pl["user_name"])

    iw = _mk_iw_for_ctx()
    ctx = iw._ir_build_context({
        "question": "我是谁", "user_name": _pl["user_name"],
        "correlation_id": "cid-t5", "is_test": _pl["is_test"],
        "session_id": _pl["session_id"]})
    assert ctx is not None and ctx.user_name == "小林", ctx and ctx.user_name
    ans = _rule_answer("我是谁", ctx.user_name)
    assert "小林" in ans and "你是测试" not in ans, ans

    # 全局仍是污染值时，直接 _send_chat_message 也必须用消息级身份
    cs2 = _mk_chat_full("测试")
    cs2._send_chat_message("我是谁", "我是谁")
    pl2 = cs2.pulse_core.emitted[-1]["payload"]
    assert pl2["user_name"] == "小林" and "测试" not in pl2["user_name"]

    # test 会话：最多回答测试会话/当前测试轮次，不得输出「你是测试」改写控制台
    ans_test = _rule_answer("我是谁", "测试")
    assert "你是测试" not in ans_test, ans_test
    ans_test2 = _SupportStub()._build_who_are_you_response("测试", None)
    assert "你是测试" not in ans_test2, ans_test2
    assert "测试" in ans_test2
    # 未知身份不回「你是测试」
    for _unk in ("", "未知身份", "unknown"):
        _ans_u = _rule_answer("我是谁", _unk)
        assert "你是测试" not in str(_ans_u), (_unk, _ans_u)


def test_t6_s04_recovery_and_switch_combinations(monkeypatch):
    monkeypatch.setattr(config, "PULSE_DEFAULT_USER", "小林", raising=False)
    # 同一实例先 test 再控制台：S-03 开，身份不串
    _set_switches(monkeypatch, M49482_MESSAGE_IDENTITY_CONTEXT=True,
                  M49482_TEST_PRESENCE_ISOLATED=False,
                  M49482_PRESENCE_SCOPE_GUARD=False)
    cs = _mk_chat_full("测试")
    cs._send_chat_message("test hi", "test hi", is_test=True, actor_role="owner")
    pl_t = cs.pulse_core.emitted[-1]["payload"]
    assert pl_t["is_test"] is True and pl_t["user_name"] == "测试"
    cs._current_user_name = "测试"
    cs._send_chat_message("我是谁", "我是谁")
    pl_c = cs.pulse_core.emitted[-1]["payload"]
    assert pl_c["user_name"] == "小林" and pl_c["is_test"] is False
    assert "你是测试" not in _rule_answer("我是谁", pl_c["user_name"])

    # 三个开关所有组合都不抛异常（隔离 fake）
    for _a in (False, True):
        for _b in (False, True):
            for _c in (False, True):
                _set_switches(monkeypatch, M49482_TEST_PRESENCE_ISOLATED=_a,
                              M49482_PRESENCE_SCOPE_GUARD=_b,
                              M49482_MESSAGE_IDENTITY_CONTEXT=_c)
                _srv = _web_send(monkeypatch, {"message": "hi", "is_test": True,
                                               "actor_role": "owner"})
                assert isinstance(_srv, _FakeServer)
                _ppm = [p for p in _srv.info_field.published
                        if p.get("event_type") == "chat.user_presence_detected"]
                _sa = _mk_sa()
                for _p in _ppm:
                    _sa._on_user_presence(_p["payload"])
                _cs = _mk_cs("小林")
                _cs._on_global_event({"event_type": "persona.switched",
                                      "payload": {"current_user": "测试",
                                                  "is_test": True}})
                assert isinstance(_cs._current_user_name, str)
                _ans = _rule_answer("我是谁", "小林")
                assert isinstance(_ans, str) and "你是测试" not in _ans


# ------------------------------------------------------------------ WP2
def _tg(tmp_path):
    return TGClass(str(tmp_path))


def _touch_project_file(tmp_path, rel="mod.py"):
    p = tmp_path / rel
    p.write_text("x = 1\n", encoding="utf-8")
    return str(p)


def test_t7_wp2_off_old_behavior(monkeypatch, tmp_path):
    _set_switches(monkeypatch, M49482_ANTI_GREEN=False)
    tg = _tg(tmp_path)
    _touch_project_file(tmp_path, "mod.py")
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("x", 1)))
    r_to = tg._run_ruff_check("mod.py")
    assert r_to == {"passed": True, "detail": "RUFF 超时（跳过，不阻断）"}, r_to
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            FileNotFoundError("ruff missing")))
    r_ex = tg._run_ruff_check("mod.py")
    assert r_ex["passed"] is True and "RUFF 不可用（跳过）" in r_ex["detail"]
    assert "criteria_version" not in r_ex

    # 往返异常旧：passed=True
    tg2 = _tg(tmp_path / "rt")
    tg2._render_roundtrip_script = lambda *a, **k: "print('x')\n"
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r_rt = tg2._run_roundtrip_test({"id": "p1", "file": "organs/body/PulseSnapshot.py"})
    assert r_rt["passed"] is True and "往返测试异常（跳过）" in r_rt["detail"]

    # 兼容脚本写入失败旧：passed=True
    tg3 = _tg(tmp_path / "cp")
    _blk = tmp_path / "blocker"
    _blk.write_text("x", encoding="utf-8")
    tg3._test_dir = str(_blk)
    tg3._render_compat_script = lambda *a, **k: "print('x')\n"
    r_cw = tg3._run_compat_test({"id": "c1", "file": "organs/body/PulseSnapshot.py"})
    assert r_cw["passed"] is True and "脚本写入失败（跳过）" in r_cw["detail"]
    # 兼容异常旧：passed=True
    tg4 = _tg(tmp_path / "cp2")
    tg4._render_compat_script = lambda *a, **k: "print('x')\n"
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r_ce = tg4._run_compat_test({"id": "c2", "file": "organs/body/PulseSnapshot.py"})
    assert r_ce["passed"] is True and "兼容测试异常（跳过）" in r_ce["detail"]

    # subproc 空输入旧：ok=True parsed=0 failed=0 且父进程 cap_consumed=True
    _empty = SP_MOD._exec_task({"kind": "ast_check", "payload": {}})
    assert _empty == {"ok": True, "parsed": 0, "failed": 0, "errors": []}, _empty
    _pool = SP_MOD.run_verify_tasks(
        [{"task_id": "t0", "kind": "ast_check", "payload": {}}],
        max_workers=1, allow_info_field=False)
    _r0 = _pool["results"][0]
    assert _r0["success"] is True and _r0["cap_consumed"] is True, _r0
    assert "criteria_version" not in _r0

    # action_executor 旧回读/旧 _exec_read
    r_rb = AE_MOD._m49386_readback(lambda **kw: {"a": 1}, {}, {}, {})
    assert r_rb["stable"] is True and r_rb["note"] == "回读非空（稳定只读回执）"
    seq = {"n": 0}

    def _fn_old(**_kw):
        seq["n"] += 1
        if seq["n"] == 1:
            return {"k": 1}
        raise RuntimeError("readback boom")
    monkeypatch.setattr(AE_MOD, "_resolve_callable", lambda a, p: (_fn_old, None))
    monkeypatch.setattr(AE_MOD, "_action_audit_on", lambda: False)
    _act = {"action_id": "a-old", "kind": "read",
            "verify": {"type": "is_dict"}}
    _res_old = AE_MOD._exec_read(_act, {}, 0)
    assert _res_old["ok"] is True and "criteria_version" not in _res_old, _res_old
    assert _res_old["readback"]["attempted"] is True


def test_t8_wp2_on_testgenerator_five_branches(monkeypatch, tmp_path):
    _set_switches(monkeypatch, M49482_ANTI_GREEN=True)
    _touch_project_file(tmp_path, "mod.py")

    # 1/2 ruff timeout + unavailable
    tg = _tg(tmp_path)
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("x", 1)))
    r1 = tg._run_ruff_check("mod.py")
    assert r1["passed"] is False and r1.get("skipped") is True, r1
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            FileNotFoundError("ruff missing")))
    r2 = tg._run_ruff_check("mod.py")
    assert r2["passed"] is False and r2.get("skipped") is True, r2

    # 3 roundtrip exception
    tg2 = _tg(tmp_path / "rt")
    tg2._render_roundtrip_script = lambda *a, **k: "print('x')\n"
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r3 = tg2._run_roundtrip_test({"id": "p1", "file": "organs/body/PulseSnapshot.py"})
    assert r3["passed"] is False and r3.get("skipped") is True, r3

    # 4 compat write failure
    tg3 = _tg(tmp_path / "cp")
    _blk = tmp_path / "blocker"
    _blk.write_text("x", encoding="utf-8")
    tg3._test_dir = str(_blk)
    tg3._render_compat_script = lambda *a, **k: "print('x')\n"
    r4 = tg3._run_compat_test({"id": "c1", "file": "organs/body/PulseSnapshot.py"})
    assert r4["passed"] is False and r4.get("skipped") is True, r4

    # 5 compat exception
    tg4 = _tg(tmp_path / "cp2")
    tg4._render_compat_script = lambda *a, **k: "print('x')\n"
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r5 = tg4._run_compat_test({"id": "c2", "file": "organs/body/PulseSnapshot.py"})
    assert r5["passed"] is False and r5.get("skipped") is True, r5

    # 已修的 L345/L363/L411 仍 False
    tg5 = _tg(tmp_path / "fixed")
    _blk2 = tmp_path / "blocker2"
    _blk2.write_text("x", encoding="utf-8")
    tg5._test_dir = str(_blk2)
    tg5._render_roundtrip_script = lambda *a, **k: "print('x')\n"
    r_w = tg5._run_roundtrip_test({"id": "w", "file": "organs/body/PulseSnapshot.py"})
    assert r_w["passed"] is False
    tg6 = _tg(tmp_path / "rt_to")
    tg6._render_roundtrip_script = lambda *a, **k: "print('x')\n"
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("x", 1)))
    assert tg6._run_roundtrip_test(
        {"id": "to", "file": "organs/body/PulseSnapshot.py"})["passed"] is False
    tg7 = _tg(tmp_path / "cp_to")
    tg7._render_compat_script = lambda *a, **k: "print('x')\n"
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("x", 1)))
    assert tg7._run_compat_test(
        {"id": "cto", "file": "organs/body/PulseSnapshot.py"})["passed"] is False

    # 聚合 all_passed/passed 必须 False + criteria_version 顶层
    (tmp_path / "agg").mkdir(parents=True, exist_ok=True)
    _touch_project_file(tmp_path / "agg", "mod.py")
    tg8 = _tg(tmp_path / "agg")
    tg8._check_syntax = lambda p: {"passed": True}
    tg8._generate_test_script = lambda *a, **k: None
    tg8._run_regression_tests = lambda: {"passed": True, "summary": "ok"}
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("x", 1)))
    _ag = tg8.generate_and_run({"id": "agg1", "file": "mod.py",
                                "modified_code": "x = 1\n"})
    assert _ag["passed"] is False, _ag
    assert _ag["stages"]["ruff"]["passed"] is False
    assert _ag["stages"]["ruff"].get("skipped") is True
    assert _ag.get("criteria_version") == "anti_green_v1", _ag


def test_t9_wp2_on_subproc_empty_and_valid_and_syntax(monkeypatch, tmp_path):
    _set_switches(monkeypatch, M49482_ANTI_GREEN=True)
    r_empty = SP_MOD._exec_task({"kind": "ast_check", "payload": {}})
    assert r_empty["ok"] is False and r_empty["parsed"] == 0
    assert r_empty["failed"] == 0 and r_empty.get("error") == "empty_patch"
    assert r_empty.get("criteria_version") == "anti_green_v1"
    r_empty2 = SP_MOD._exec_task(
        {"kind": "ast_check", "payload": {"texts": [], "paths": []}})
    assert r_empty2["ok"] is False and r_empty2["error"] == "empty_patch"
    r_ok = SP_MOD._exec_task(
        {"kind": "ast_check", "payload": {"texts": ["x = 1\n"]}})
    assert r_ok["ok"] is True and r_ok["parsed"] == 1 and r_ok["failed"] == 0
    assert r_ok.get("criteria_version") == "anti_green_v1"
    r_bad = SP_MOD._exec_task(
        {"kind": "ast_check", "payload": {"texts": ["def ("]}})
    assert r_bad["ok"] is False and r_bad["failed"] > 0
    assert r_bad.get("criteria_version") == "anti_green_v1"

    _tp = tmp_path / "ok.py"
    _tp.write_text("y = 2\n", encoding="utf-8")
    r_path = SP_MOD._exec_task(
        {"kind": "ast_check", "payload": {"paths": [str(_tp)]}})
    assert r_path["ok"] is True and r_path["parsed"] == 1
    _bp = tmp_path / "bad.py"
    _bp.write_text("def (", encoding="utf-8")
    r_badp = SP_MOD._exec_task(
        {"kind": "ast_check", "payload": {"paths": [str(_bp)]}})
    assert r_badp["ok"] is False and r_badp["failed"] > 0

    _pool = SP_MOD.run_verify_tasks([
        {"task_id": "e", "kind": "ast_check", "payload": {}},
        {"task_id": "g", "kind": "ast_check", "payload": {"texts": ["x = 1\n"]}},
        {"task_id": "b", "kind": "ast_check", "payload": {"texts": ["def ("]}},
    ], max_workers=1, allow_info_field=False)
    _res = _pool["results"]
    assert [r["task_id"] for r in _res] == ["e", "g", "b"]
    assert _res[0]["success"] is False and _res[0]["cap_consumed"] is False
    assert _res[0].get("criteria_version") == "anti_green_v1"
    assert _res[0].get("error") == "empty_patch", _res[0]
    assert _res[1]["success"] is True and _res[1]["cap_consumed"] is True
    assert _res[1].get("criteria_version") == "anti_green_v1"
    assert _res[2]["success"] is False and _res[2]["cap_consumed"] is False
    assert _res[2].get("criteria_version") == "anti_green_v1"


def test_t10_wp2_on_readback_compare_and_fail_semantics(monkeypatch):
    _set_switches(monkeypatch, M49482_ANTI_GREEN=True)
    rb = AE_MOD._m49386_readback
    r_eq = rb(lambda **k: {"a": 1}, {}, {}, {}, first_result={"a": 1})
    assert r_eq["attempted"] is True and r_eq["changed"] is False
    assert r_eq["stable"] is True and "一致" in r_eq["note"]
    r_diff = rb(lambda **k: {"a": 2}, {}, {}, {}, first_result={"a": 1})
    assert r_diff["changed"] is True and r_diff["stable"] is False
    assert "不同" in r_diff["note"]
    for _ret in (None, "", {}, []):
        r_emp = rb(lambda **k: _ret, {}, {}, {}, first_result={"a": 1})
        assert r_emp["reason_code"] == "EMPTY_RESULT", (repr(_ret), r_emp)
        assert r_emp["changed"] is False and r_emp["stable"] is False
    r_emp1 = rb(lambda **k: {"a": 1}, {}, {}, {}, first_result={})
    assert r_emp1["reason_code"] == "EMPTY_RESULT"
    assert r_emp1["changed"] is False and r_emp1["stable"] is False

    def _boom(**_kw):
        raise RuntimeError("rb boom")
    r_err = rb(_boom, {}, {}, {}, first_result={"a": 1})
    assert r_err["attempted"] is True and r_err["stable"] is None
    assert r_err["reason_code"] == "READBACK_ERROR"

    monkeypatch.setattr(AE_MOD, "_action_audit_on", lambda: False)
    _act = {"action_id": "a-t10", "kind": "read", "verify": {"type": "is_dict"}}

    def _seq(vals):
        _it = iter(vals)

        def _fn(**_kw):
            _v = next(_it)
            if isinstance(_v, Exception):
                raise _v
            return _v
        return _fn

    # equal -> verified ok true
    monkeypatch.setattr(AE_MOD, "_resolve_callable",
                        lambda a, p: (_seq([{"k": 1}, {"k": 1}]), None))
    r = AE_MOD._exec_read(_act, {}, 5000)
    assert r["ok"] is True and r["verified"]["readback"]["stable"] is True
    assert r["verified"]["readback"]["changed"] is False
    assert r.get("criteria_version") == "anti_green_v1"

    # different -> changed True stable False
    monkeypatch.setattr(AE_MOD, "_resolve_callable",
                        lambda a, p: (_seq([{"k": 1}, {"k": 2}]), None))
    r2 = AE_MOD._exec_read(_act, {}, 5000)
    assert r2["verified"]["readback"]["changed"] is True
    assert r2["verified"]["readback"]["stable"] is False
    assert r2.get("criteria_version") == "anti_green_v1"

    # readback empty -> EMPTY_RESULT, verified ok false, top ok false under anti_green
    monkeypatch.setattr(AE_MOD, "_resolve_callable",
                        lambda a, p: (_seq([{"k": 1}, {}]), None))
    r3 = AE_MOD._exec_read(_act, {}, 5000)
    assert r3["verified"]["readback"]["reason_code"] == "EMPTY_RESULT"
    assert r3["verified"]["ok"] is False and r3["ok"] is False
    assert r3.get("criteria_version") == "anti_green_v1"

    # readback exception -> READBACK_ERROR + top ok False independent of honest_on
    monkeypatch.setattr(AE_MOD, "_resolve_callable",
                        lambda a, p: (_seq([{"k": 1}, RuntimeError("rb")]), None))
    monkeypatch.setattr(AE_MOD, "_m49310_honest_on", lambda: False)
    r4 = AE_MOD._exec_read(_act, {}, 5000)
    assert r4["verified"]["readback"]["reason_code"] == "READBACK_ERROR"
    assert r4["verified"]["ok"] is False and r4["ok"] is False
    assert r4.get("reason_code") == "READBACK_ERROR"
    assert r4.get("criteria_version") == "anti_green_v1"


def test_t11_wp2_on_timeout_budget_and_off_old(monkeypatch):
    _set_switches(monkeypatch, M49482_ANTI_GREEN=True)
    monkeypatch.setattr(AE_MOD, "_action_audit_on", lambda: False)
    monkeypatch.setattr(AE_MOD, "_m49310_honest_on", lambda: False)
    _act = {"action_id": "a-t11", "kind": "read", "verify": {"type": "is_dict"}}
    calls = {"n": 0}

    def _slow(**_kw):
        calls["n"] += 1
        time.sleep(0.06)
        return {"k": 1}
    monkeypatch.setattr(AE_MOD, "_resolve_callable", lambda a, p: (_slow, None))
    r_to = AE_MOD._exec_read(_act, {}, 20)
    assert calls["n"] == 1, calls
    assert r_to["ok"] is False and r_to.get("reason_code") == "READ_TIMEOUT"
    assert r_to.get("elapsed_ms") is not None and r_to["elapsed_ms"] >= 20
    assert r_to.get("timeout_ms") == 20
    assert r_to["readback"]["attempted"] is False
    assert r_to["verified"]["ok"] is False
    assert r_to["verified"]["readback"]["attempted"] is False
    assert r_to.get("criteria_version") == "anti_green_v1"

    # 未超预算：正常回读（调用数=2）
    calls["n"] = 0
    r_ok = AE_MOD._exec_read(_act, {}, 5000)
    assert calls["n"] == 2, calls
    assert r_ok["ok"] is True
    assert r_ok["readback"]["attempted"] is True
    assert r_ok.get("criteria_version") == "anti_green_v1"
    assert r_ok.get("reason_code") != "READ_TIMEOUT"

    # 开关关：旧行为（不预算拦截、无 criteria/elapsed/timeout 键）
    _set_switches(monkeypatch, M49482_ANTI_GREEN=False)
    calls["n"] = 0
    r_old = AE_MOD._exec_read(_act, {}, 1)
    assert calls["n"] == 2, calls
    assert r_old["ok"] is True
    assert "criteria_version" not in r_old
    assert r_old.get("reason_code") != "READ_TIMEOUT"
    assert "elapsed_ms" not in r_old and "timeout_ms" not in r_old


def test_t12_wp2_on_no_data_mutation_or_approval(monkeypatch, tmp_path):
    _set_switches(monkeypatch, M49482_ANTI_GREEN=True)
    monkeypatch.setattr(AE_MOD, "_action_audit_on", lambda: False)
    # 哨兵：历史质量报告 / 待审补丁文件不得被本批代码改写
    _q = tmp_path / "patch_quality_report.json"
    _q.write_text('{"sentinel": 1}', encoding="utf-8")
    _p = tmp_path / "pending_patches.json"
    _p.write_text('{"pending": []}', encoding="utf-8")
    _before = {str(_q): _q.read_bytes(), str(_p): _p.read_bytes()}

    tg = _tg(tmp_path)
    tg._check_syntax = lambda p: {"passed": True}
    tg._generate_test_script = lambda *a, **k: None
    tg._run_regression_tests = lambda: {"passed": True, "summary": "ok"}
    monkeypatch.setattr(TG_MOD.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            subprocess.TimeoutExpired("x", 1)))
    _touch_project_file(tmp_path, "mod.py")
    _g = tg.generate_and_run({"id": "t12", "file": "mod.py",
                              "modified_code": "x = 1\n"})
    assert _g["passed"] is False and _g.get("criteria_version") == "anti_green_v1"

    _e = SP_MOD._exec_task({"kind": "ast_check", "payload": {"texts": ["x=1\n"]}})
    assert _e["ok"] is True and _e.get("criteria_version") == "anti_green_v1"

    monkeypatch.setattr(AE_MOD, "_resolve_callable",
                        lambda a, p: (lambda **kw: {"k": 1}, None))
    _r = AE_MOD._exec_read({"action_id": "a-t12", "kind": "read",
                            "verify": {"type": "is_dict"}}, {}, 5000)
    assert _r["ok"] is True and _r.get("criteria_version") == "anti_green_v1"

    for _path, _bytes in _before.items():
        assert open(_path, "rb").read() == _bytes, _path
    assert not (tmp_path / "data" / "pending_patches.json").exists()
    # 未触发自动审批/补丁生成文件
    assert not any(p.name.startswith("pending_patch_apply") for p in tmp_path.rglob("*"))


# ------------------------------------------------------------------ WP3
def _fill_rfl(loop, success_count, total=10):
    loop._quality_window.clear()
    for _i in range(total):
        loop._quality_window.append({
            "method": "rule_reason", "relevance_score": 0.8,
            "success": _i < success_count, "latency_ms": 100.0,
            "timestamp": time.time(), "metadata": {},
        })
    loop._last_optimization_time = 0.0


def test_t13_wp3_off_no_top_key_and_on_top_rate_logs_consistent(monkeypatch):
    # 开：全成功窗口 success_rate=1.0，顶层键与窗口一致
    _set_switches(monkeypatch, M49482_RFL_LOG_TOPRATE=True)
    rfl = ReasoningFeedbackLoop(window_size=10, min_interval=10,
                                success_threshold=0.7)
    _fill_rfl(rfl, 10)
    _r = rfl.optimize_params()
    assert _r is not None
    assert _r.get("success_rate") == 1.0
    assert _r["window_stats"]["success_rate"] == 1.0
    assert _r["success_rate"] == _r["window_stats"]["success_rate"]
    assert _r["changes"].get("top_k", 0) < 0

    # 低成功窗口（2/10=0.2 < 0.55）：仍走增量分支，顶层与窗口一致
    rfl2 = ReasoningFeedbackLoop(window_size=10, min_interval=10,
                                 success_threshold=0.7)
    _fill_rfl(rfl2, 2)
    _r2 = rfl2.optimize_params()
    assert _r2 is not None
    assert _r2["success_rate"] == 0.2
    assert _r2["window_stats"]["success_rate"] == 0.2
    assert _r2["changes"].get("top_k", 0) > 0
    assert any("增加推理资源" in s for s in _r2["reasons"])

    # 关：顶层键不存在（逐字旧 schema）
    _set_switches(monkeypatch, M49482_RFL_LOG_TOPRATE=False)
    rfl3 = ReasoningFeedbackLoop(window_size=10, min_interval=10,
                                 success_threshold=0.7)
    _fill_rfl(rfl3, 10)
    _r3 = rfl3.optimize_params()
    assert _r3 is not None and "success_rate" not in _r3
    assert _r3["window_stats"]["success_rate"] == 1.0

    # record_quality 日志：开时同一行成功率=与原因=一致；关时旧 0.00 vs 1.00 行为保留
    class _LogCap:
        def __init__(self):
            self.lines = []

        def info(self, msg, *a, **k):
            self.lines.append(msg % a if a else str(msg))

    import nucleus.logger as LOGMOD
    _cap = _LogCap()
    _orig_gml = LOGMOD.get_module_logger
    LOGMOD.get_module_logger = lambda name=None: _cap
    try:
        _set_switches(monkeypatch, M49482_RFL_LOG_TOPRATE=True)
        rfl4 = ReasoningFeedbackLoop(window_size=10, min_interval=10,
                                     success_threshold=0.7)
        for _i in range(10):
            rfl4._last_optimization_time = 0.0
            rfl4.record_quality("rule_reason", 0.8, True, 50.0)
        _line_on = [_m for _m in _cap.lines if "[推理反馈闭环]" in _m][-1]
        assert "成功率=1.00" in _line_on and "成功率1.00" in _line_on, _line_on

        _cap.lines.clear()
        _set_switches(monkeypatch, M49482_RFL_LOG_TOPRATE=False)
        rfl5 = ReasoningFeedbackLoop(window_size=10, min_interval=10,
                                     success_threshold=0.7)
        for _i in range(10):
            rfl5._last_optimization_time = 0.0
            rfl5.record_quality("rule_reason", 0.8, True, 50.0)
        _line_off = [_m for _m in _cap.lines if "[推理反馈闭环]" in _m][-1]
        assert "成功率=0.00" in _line_off and "成功率1.00" in _line_off, _line_off
    finally:
        LOGMOD.get_module_logger = _orig_gml


def test_t14_compile_changed_python_files():
    import py_compile
    files = [
        "config.py", "nucleus/truth_foundation.py",
        "functions/web_chat.py", "functions/chat/chat_service.py",
        "organs/identity/PulseSelfAwareness.py", "organs/brain/PulseCortex.py",
        "organs/brain/PulseInnerWorld.py",
        "organs/brain/pulse_inner_world_support.py",
        "nucleus/evolution/TestGenerator.py",
        "nucleus/evolution/subproc_verify_pool.py",
        "nucleus/self_index/action_executor.py",
        "nucleus/reasoning/ReasoningFeedbackLoop.py",
    ]
    for _f in files:
        py_compile.compile(_f, doraise=True)
