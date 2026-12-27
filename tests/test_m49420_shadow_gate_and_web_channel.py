# -*- coding: utf-8 -*-
"""★493.420 A157 影子门控收口 + A158 Web 测试通道回归（T01~T11）。

全部真实函数调用 / 临时 HTTP / tmp_path 隔离；不联网、不调真实模型、不写生产 data。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.request
from collections import deque
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import ChatEvent, DigestEvent, MouthEvent
from nucleus._silent_except import silent_exc
from functions import web_chat as WC
import functions.chat.chat_service as CS
from organs.body.PulseLung import PulseLung, _m416_shadow_set


# ------------------------------------------------------------------ 刀1 helpers
class _FakeConcMgr:
    def __init__(self):
        self._cfg = {"all_channels_full_wait": 0.0}
        self.records = []

    def acquire(self, name, blocking=False):
        return True

    def release(self, name):
        return None

    def record_result(self, name, success, **kw):
        self.records.append((name, bool(success)))
        return {"adjusted": True, "old": 1, "new": 2, "reason": "test"}


def _mk_lung(monkeypatch, reply="回答"):
    l = PulseLung.__new__(PulseLung)
    logs = []
    mgr = _FakeConcMgr()
    upd = []
    l._logs = logs
    l._log = lambda lv, msg, *a, **k: logs.append((str(lv), str(msg)))
    l._channel_concurrency = lambda: mgr
    l._get_channel_health = lambda: None
    l._update_channel_health = lambda *a, **k: upd.append(a)
    l._record_channel_latency = lambda *a, **k: None
    l._m40_dep_tracking_enabled = lambda: False
    l._m40_trace_enabled = lambda: False
    l._m41_cache_observe_enabled = lambda: False
    l._gateway_channel = lambda: None
    l._is_advanced_task = lambda m: False
    l._prefer_cheap_channels = lambda c, is_background=False: c
    l._prefer_paid_channels = lambda c, caller=None: c
    l._m32_apply_quota_policy = lambda c: c
    l._m360_order_candidates = lambda c: c
    l._m418_balance_candidates = lambda c, caller="unknown": c
    l._m491_smart_rotate = lambda c: c
    l._current_call_is_background = False
    l._model_quality = {}
    l._model_quality_lock = threading.Lock()
    l._model_quality_window = 10
    l._channel_health = None
    l._call_channel = lambda ch, prompt, **kw: reply
    channels = [{"name": "shadow-ch", "model": "m1", "api_url": "http://x",
                 "api_key": "k", "priority": 1}]
    monkeypatch.setattr(config, "get_active_channels", lambda *a, **k: list(channels),
                        raising=False)
    return l, mgr, upd, logs


def test_t01_shadow_success_zero_side_effects(monkeypatch):
    logs = []
    l, mgr, upd, logs = _mk_lung(monkeypatch, "回答")
    l._log = lambda lv, msg, *a, **k: logs.append((str(lv), str(msg)))
    _m416_shadow_set(True)
    try:
        l._m363_quality_counts = {}
        l._m363_quality_last = {}
        out = l._call_via_channels("影子问题", "m1", caller="user_dialog")
        assert out == "回答"
        assert mgr.records == [], "影子成功不得调 record_result"
        assert upd == [], "影子成功不得写渠道健康"
        assert l._model_quality == {}, "影子成功不得写 _model_quality"
        assert l._m363_quality_counts == {}
        assert l._m363_quality_hit() is False
        _joined = "\n".join(m for _lv, m in logs)
        assert "[影子渠道]" in _joined and "调用成功" in _joined, _joined
        assert "[通道] shadow-ch 调用成功" not in _joined
        assert "[渠道] shadow-ch 调用成功" not in _joined
    finally:
        _m416_shadow_set(False)


def test_t02_shadow_failure_quality_signals_zero_side_effects(monkeypatch):
    l, mgr, upd, logs = _mk_lung(monkeypatch, None)
    l._call_channel = lambda ch, prompt, **kw: None
    _m416_shadow_set(True)
    try:
        l._m363_quality_counts = {}
        l._m363_quality_last = {}
        out = l._call_via_channels("影子失败问题", "m1", caller="user_dialog")
        assert out is None
        assert mgr.records == []
        assert upd == []
        assert l._model_quality == {}
        assert l._m363_quality_counts == {}
        assert l._m363_quality_hit() is False
        # 直接触发多类质量信号入口：影子期间全部不计数/不写末次
        for _kind in ("parse_failed", "retry_exceeded", "truncated", "empty_reply"):
            l._m363_note_quality_signal(_kind, "影子")
        l._adjust_channel_concurrency("shadow-ch", False, latency=0.1)
        assert l._m363_quality_counts == {}
        assert l._m363_quality_last == {}
        assert l._m363_quality_hit() is False
        assert mgr.records == []
        _joined = "\n".join(m for _lv, m in logs)
        assert "[影子渠道]" in _joined and "调用失败" in _joined, _joined
        assert "[渠道] shadow-ch 调用失败" not in _joined
    finally:
        _m416_shadow_set(False)


def test_t03_non_shadow_real_path_still_records(monkeypatch):
    l, mgr, upd, logs = _mk_lung(monkeypatch, "真实回答")
    _m416_shadow_set(False)
    l._m363_quality_counts = {}
    l._m363_quality_last = {}
    out = l._call_via_channels("真实问题", "m1", caller="user_dialog")
    assert out == "真实回答"
    assert mgr.records and mgr.records[-1] == ("shadow-ch", True), mgr.records
    assert len(upd) >= 1
    assert l._model_quality.get("m1", {}).get("success") == 1
    _joined = "\n".join(m for _lv, m in logs)
    assert "[渠道] shadow-ch 调用成功" in _joined, _joined
    assert "[影子渠道]" not in _joined
    # 失败路径真实记录 + 质量信号
    l2, mgr2, upd2, logs2 = _mk_lung(monkeypatch, None)
    l2._call_channel = lambda ch, prompt, **kw: None
    l2._m363_quality_counts = {}
    l2._m363_quality_last = {}
    out2 = l2._call_via_channels("真实失败问题", "m1", caller="user_dialog")
    assert out2 is None
    assert mgr2.records and mgr2.records[-1] == ("shadow-ch", False)
    assert len(upd2) >= 1
    l2._m363_note_quality_signal("parse_failed", "坏JSON")
    assert l2._m363_quality_counts.get("parse_failed") == 1
    assert l2._m363_quality_hit() is True
    _joined2 = "\n".join(m for _lv, m in logs2)
    assert "[渠道] shadow-ch 调用失败" in _joined2
    assert "[影子渠道]" not in _joined2


# ------------------------------------------------------------------ A158 HTTP helpers
class _FakeInfo:
    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)
        return True

    def get_current(self, *a, **k):
        return None


class _FakeCore:
    def __init__(self):
        self.emitted = []

    def emit(self, **kw):
        self.emitted.append(kw)
        return {"event_type": kw.get("event_type"), "payload": dict(kw.get("payload") or {})}


class _Srv(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


def _start_web():
    srv = _Srv(("127.0.0.1", 0), WC.WebChatHandler)
    srv.info_field = _FakeInfo()
    srv.pulse_core = _FakeCore()
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    return srv, int(srv.server_address[1])


def _http_json(port, path, payload=None):
    _op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    _data = None
    _headers = {}
    _method = "GET"
    if payload is not None:
        _data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        _headers = {"Content-Type": "application/json"}
        _method = "POST"
    _req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=_data,
                                  headers=_headers, method=_method)
    with _op.open(_req, timeout=5.0) as _r:
        return _r.status, json.loads(_r.read().decode("utf-8") or "{}")


def _reset_wc(monkeypatch):
    monkeypatch.setattr(WC, "_reply_queue", deque(maxlen=200))
    monkeypatch.setattr(WC, "_reply_seq", 0)


def test_t04_cursor_replies_since_and_legacy_clear(monkeypatch):
    _reset_wc(monkeypatch)
    user = WC.push_user_message("网页里的问题", user_name="星轨", actor_role="star",
                                session_id="star_s1", message_id="mid-1",
                                client_msg_id="c-web-1")
    assert user["role"] == "user" and user["seq"] == 1
    WC.push_reply("曈曈的回答", source="lung", correlation_id="mid-1",
                  session_id="star_s1", is_test=True)
    srv, port = _start_web()
    try:
        _st1, r1 = _http_json(port, "/replies?since=0")
        assert [x["seq"] for x in r1["replies"]] == [1, 2], r1
        assert r1["replies"][0]["role"] == "user"
        assert r1["replies"][0]["client_msg_id"] == "c-web-1"
        assert r1["replies"][1]["role"] == "assistant"
        assert r1["replies"][1]["reply_to"] == "mid-1"
        assert r1["cursor"] == 2
        _st2, r2 = _http_json(port, "/replies?since=0")
        assert [x["seq"] for x in r2["replies"]] == [1, 2], "since 重复调用不得丢事件"
        assert r2["cursor"] == 2, "cursor 单调"
        WC.push_reply("第二答", source="cortex", correlation_id="mid-2")
        _st3, r3 = _http_json(port, "/replies?since=2")
        assert [x["seq"] for x in r3["replies"]] == [3], r3
        assert r3["cursor"] == 3
        # 不传 since：旧行为仍全取并清空
        _st4, r4 = _http_json(port, "/replies")
        assert [x["seq"] for x in r4["replies"]] == [1, 2, 3], r4
        _st5, r5 = _http_json(port, "/replies")
        assert r5["replies"] == []
    finally:
        srv.shutdown(); srv.server_close()


def test_t05_page_cursor_single_flight_and_client_msg_id_http(monkeypatch):
    html = WC.WEB_CHAT_HTML
    assert "fetch('/replies')" not in html, "页面不得再有裸 /replies 调用"
    assert "fetch('/replies?since=" in html
    assert "let replyCursor = 0;" in html
    assert "let polling = false;" in html
    assert html.count("setInterval(") == 1, "只保留一套轮询"
    assert "data-client-msg-id" in html
    assert "client_msg_id" in html and "clientMsgId" in html
    assert "reply.role === 'user'" in html
    assert "seenClientMsgIds" in html and "roleDisplay" in html
    _reset_wc(monkeypatch)
    monkeypatch.setattr(WC, "_m420_safe_print", lambda m: None)
    srv, port = _start_web()
    try:
        _st, resp = _http_json(port, "/send", {"message": "页面发送的问题",
                                               "client_msg_id": "web:c1"})
        assert _st == 200 and resp.get("status") == "sent", resp
        assert resp.get("message_id") and resp.get("correlation_id") == resp["message_id"]
        msg_ev = [e for e in srv.pulse_core.emitted
                  if e.get("event_type") == ChatEvent.MESSAGE][-1]
        assert msg_ev["payload"].get("client_msg_id") == "web:c1"
        # 后台接口注入，不带 client_msg_id
        _st2, resp2 = _http_json(port, "/send", {"message": "后台注入的问题"})
        assert _st2 == 200 and resp2.get("status") == "sent"
        _st3, rr = _http_json(port, "/replies?since=0")
        _rows = rr.get("replies") or []
        assert any(x.get("content") == "页面发送的问题" and x.get("role") == "user"
                   and x.get("client_msg_id") == "web:c1" for x in _rows), _rows
        assert any(x.get("content") == "后台注入的问题" and x.get("role") == "user"
                   and x.get("client_msg_id") == "" for x in _rows), _rows
    finally:
        srv.shutdown(); srv.server_close()


def _patch_chat_side_effects(monkeypatch):
    monkeypatch.setattr(CS, "_m188_safe_print", lambda *a, **k: None)
    try:
        import nucleus.self_index.answer_source as _as
        monkeypatch.setattr(_as, "record_answer_source_event", lambda *a, **k: None)
    except Exception as _e_as:
        silent_exc(_e_as, where="test_m49420::patch_answer_source", level="debug")
    try:
        import nucleus.self_index.fastpath as _fp
        monkeypatch.setattr(_fp, "record_primary_answer", lambda *a, **k: None, raising=False)
    except Exception as _e_fp:
        silent_exc(_e_fp, where="test_m49420::patch_primary_answer", level="debug")


def _mk_chat_svc():
    svc = CS.ChatService.__new__(CS.ChatService)
    svc.framework = SimpleNamespace(organs={})
    svc.info_field = SimpleNamespace()
    svc.pulse_core = None
    svc._logger = None
    svc._source_icon = lambda source: ""
    svc._log = lambda *a, **k: None
    return svc


def test_t06_chat_service_reply_to_and_initiative(monkeypatch):
    _reset_wc(monkeypatch)
    _patch_chat_side_effects(monkeypatch)
    calls = []
    orig_push = WC.push_reply

    def _cap_push(content, source="", **kw):
        calls.append((content, source, dict(kw)))
        return orig_push(content, source, **kw)

    monkeypatch.setattr(CS, "_push_reply", _cap_push)
    svc = _mk_chat_svc()
    svc._on_global_event({
        "event_type": MouthEvent.REPLY,
        "payload": {"content": "这是助手的回复", "source": "lung",
                    "correlation_id": "cid_t06", "session_id": "sid_t06",
                    "is_test": True},
    })
    assert calls and calls[-1][2].get("correlation_id") == "cid_t06", calls
    assert calls[-1][2].get("session_id") == "sid_t06"
    assert calls[-1][2].get("is_test") is True
    _rows = WC.pop_replies(since_id=0)
    _assist = [x for x in _rows if x.get("role") == "assistant"]
    assert _assist and _assist[-1].get("reply_to") == "cid_t06", _rows
    assert _assist[-1].get("source") == "lung"
    # initiative 主动消息：仍是 assistant、source 前缀保持 initiative_*
    svc._on_global_event({
        "event_type": MouthEvent.REPLY,
        "payload": {"content": "主动消息内容", "source": "initiative_growth_sharing",
                    "correlation_id": "cid_init06"},
    })
    # ★493.458 N6：主动消息永不获得 reply_to/关联 cid，带 channel=proactive
    assert calls[-1][2].get("correlation_id") is None
    assert calls[-1][2].get("channel") == "proactive"
    _rows2 = WC.pop_replies(since_id=0)
    _last = _rows2[-1]
    assert _last.get("role") == "assistant", _last
    assert str(_last.get("source") or "").startswith("initiative_"), _last
    assert _last.get("reply_to") is None, _last
    assert _last.get("channel") == "proactive", _last
    assert all(x.get("role") != "user" for x in _rows2)


class _FakeLogger:
    def __init__(self):
        self.infos = []
        self.warnings = []

    def info(self, msg, *a, **k):
        self.infos.append((str(msg), a))

    def warning(self, msg, *a, **k):
        self.warnings.append((str(msg), a))

    def _fmt(self):
        out = []
        for m, a in self.infos + self.warnings:
            try:
                out.append(m % a if a else m)
            except Exception:
                out.append(m + " " + str(a))
        return "\n".join(out)


def test_t07_send_default_compat_console_and_logger(monkeypatch, capsys):
    _reset_wc(monkeypatch)
    _fake_lg = _FakeLogger()
    monkeypatch.setattr(WC, "_m480_lg", lambda: _fake_lg)
    srv, port = _start_web()
    try:
        st, resp = _http_json(port, "/send", {"message": "你好，Web 普通消息"})
        assert st == 200 and resp.get("status") == "sent", resp
        mid = resp.get("message_id")
        assert mid and len(mid) <= 64
        assert resp.get("correlation_id") == mid
        assert "session_id" in resp
        msg_ev = [e for e in srv.pulse_core.emitted
                  if e.get("event_type") == ChatEvent.MESSAGE][-1]["payload"]
        assert msg_ev.get("is_test") is False
        assert msg_ev.get("user_name") == "访客", msg_ev
        assert msg_ev.get("message_id") == mid
        assert msg_ev.get("correlation_id") == mid
        assert msg_ev.get("client_msg_id") == ""
        assert msg_ev.get("is_synthetic") is False
        _out = capsys.readouterr().out
        assert "你好，Web 普通消息" in _out and "💬" in _out, _out
        _lg_txt = _fake_lg._fmt()
        assert "[493.420][Web输入]" in _lg_txt and "你好，Web 普通消息" in _lg_txt, _lg_txt
    finally:
        srv.shutdown(); srv.server_close()


def test_t08_send_test_metadata_and_non_loopback_and_bounds(monkeypatch, capsys):
    _reset_wc(monkeypatch)
    _fake_lg = _FakeLogger()
    monkeypatch.setattr(WC, "_m480_lg", lambda: _fake_lg)
    _loop = {"ok": True}
    monkeypatch.setattr(WC, "_m420_is_loopback_addr", lambda addr: _loop["ok"])
    srv, port = _start_web()
    try:
        st, r_star = _http_json(port, "/send", {
            "message": "测试身份问题", "is_test": True, "actor_role": "star",
            "session_id": "star_s1", "client_msg_id": "web:star:1"})
        assert st == 200 and r_star.get("status") == "sent", r_star
        mid_star = r_star["message_id"]
        p_star = [e for e in srv.pulse_core.emitted
                  if e.get("event_type") == ChatEvent.MESSAGE][-1]["payload"]
        assert p_star.get("user_name") == "星轨", p_star
        assert p_star.get("is_test") is True
        assert p_star.get("is_synthetic") is True
        assert p_star.get("session_id") == "star_s1"
        assert p_star.get("message_id") == mid_star
        assert p_star.get("actor_role") == "star"
        from nucleus import dialogue_process_trace as _tr
        assert _tr.is_test_cid(mid_star) is True
        # actor_role=lamp
        st_l, r_lamp = _http_json(port, "/send", {
            "message": "路灯身份问题", "is_test": True, "actor_role": "lamp",
            "session_id": "lamp_s1"})
        assert st_l == 200
        p_lamp = [e for e in srv.pulse_core.emitted
                  if e.get("event_type") == ChatEvent.MESSAGE][-1]["payload"]
        assert p_lamp.get("user_name") == "路灯", p_lamp
        assert p_lamp.get("is_test") is True
        # 非 loopback：is_test=true 强制降为 False
        _loop["ok"] = False
        st_n, r_non = _http_json(port, "/send", {
            "message": "非回环问题", "is_test": True, "actor_role": "owner"})
        assert st_n == 200
        p_non = [e for e in srv.pulse_core.emitted
                 if e.get("event_type") == ChatEvent.MESSAGE][-1]["payload"]
        assert p_non.get("is_test") is False, p_non
        assert p_non.get("is_synthetic") is False
        assert _tr.is_test_cid(r_non["message_id"]) is False
        # 超长/非法元数据：截断/安全兜底
        _loop["ok"] = True
        st_b, r_bad = _http_json(port, "/send", {
            "message": "超长元数据", "client_msg_id": "c" * 300,
            "session_id": "s" * 300, "actor_role": "hacker" * 50})
        assert st_b == 200
        p_bad = [e for e in srv.pulse_core.emitted
                 if e.get("event_type") == ChatEvent.MESSAGE][-1]["payload"]
        assert len(p_bad.get("client_msg_id") or "") <= 80
        assert len(p_bad.get("session_id") or "") <= 80
        assert len(p_bad.get("message_id") or "") <= 64
        assert p_bad.get("actor_role") == "owner", p_bad
        _all = capsys.readouterr().out + "\n" + _fake_lg._fmt()
        assert "[A46兜底]" not in _all
    finally:
        srv.shutdown(); srv.server_close()


def _fake_cortex_for_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    from nucleus import dialogue_process_trace as tr
    from organs.brain.PulseCortex import PulseCortex
    tr._pending.clear()
    c = PulseCortex.__new__(PulseCortex)
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    c.qica = None
    c.inner_world = None
    c.autonomous_deriver = None
    c.node_pool = None
    c._intent_routes = {}
    c._decision_count = 0
    c._pending_messages = {}
    c._pending_inner_world = {}
    c._max_pending = 200
    c._m345_dialog_ctx = {}
    c._m345_ledgered = {}
    c._m345_lock = threading.Lock()
    c._m387_user_turn_open = {}
    c._correlation_counter = 0
    c._dialog_queue = deque(maxlen=10)
    c._latest_correlation_id = ""
    c._active_correlation_id = ""
    c._cancelled_correlations = deque(maxlen=200)
    c._cancelled_correlation_set = set()
    c._dialog_output_done = deque(maxlen=200)
    c._dialog_output_done_set = set()
    c._dialog_max_queue = 8
    c._dialog_guard_stats = {"checked": 0, "dropped_cancelled": 0,
                             "dropped_stale": 0, "queued": 0, "hint_sent": 0}
    c._turn_emit_lock = threading.Lock()
    c._turn_emit_seen = {}
    c._turn_emit_dedup_count = 0
    c._m426_channel_brief = lambda: ("", "")
    c._m426_interest_brief = lambda: []
    c._m426_experience_brief = lambda content: []
    c._m426_keywords = lambda content: []
    c._m345_dialog_ctx = {}
    c._m49401_last_turn = {}
    c._m49401_last_turns = []
    emitted = []

    def _cap_emit(event_type, payload=None, **kw):
        p = dict(payload or {}) if isinstance(payload, dict) else {}
        emitted.append((event_type, p, kw))
        if event_type == MouthEvent.SPEAK and isinstance(payload, dict):
            c._m345_ledger_dialog(payload, kw)
        return {"pulse_id": "p"}

    c._emit = _cap_emit
    c._emitted_cap = emitted
    return c, tr


def _trace_rows(tr, cid):
    _p = tr.out_path()
    if not os.path.isfile(_p):
        return []
    with open(_p, encoding="utf-8") as _f:
        _rows = [json.loads(x) for x in _f if x.strip()]
    return [x for x in _rows if x.get("correlation_id") == cid]


def test_t09_trace_web_direct_reply_finished_and_no_double_write(tmp_path, monkeypatch):
    c, tr = _fake_cortex_for_trace(tmp_path, monkeypatch)
    # 使用既有意图路由（身份→mouth.speak）的带 cid 直出 payload（不改变默认路由）
    monkeypatch.setattr(config, "ENABLE_INTENT_ROUTES", True, raising=False)
    c._intent_routes = {"身份": MouthEvent.SPEAK}
    cid = "ctx:web:t09:1"
    c._on_chat_message({
        "content": "你是谁，测试一下直接出口",
        "user_name": "星轨",
        "correlation_id": cid,
        "message_id": cid,
        "session_id": "sess_t09",
        "actor_role": "star",
        "is_test": True,
        "source": "web_chat",
        "client_msg_id": "web:t09",
    })
    rows = _trace_rows(tr, cid)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row.get("stage") == "finished", row
    assert row.get("source") == "web_chat", row
    assert row.get("session_id") == "sess_t09"
    assert row.get("message_id") == cid
    assert row.get("actor_role") == "star"
    assert row.get("is_test") is True
    assert row.get("pid") == os.getpid()
    # 已 finish 再走正常 finish / 兜底：返回 None、不双写
    assert tr.finish(cid, method="lung", answer_preview="迟到") is None
    c._m420_finish_trace_pending(cid, "迟到", {"source": "cortex"})
    assert len(_trace_rows(tr, cid)) == 1
    # 正常 finish 路径先收口，再走兜底也不双写
    cid2 = "ctx:web:t09:2"
    tr.begin(cid2, "正常路径问题", "星轨", source="web_chat",
             session_id="sess_t09", message_id=cid2, actor_role="star", is_test=True)
    tr.finish(cid2, method="lung", answer_preview="正常答案")
    c._m420_finish_trace_pending(cid2, "正常答案", {"source": "cortex", "method": "lung"})
    rows2 = _trace_rows(tr, cid2)
    assert len(rows2) == 1 and rows2[0].get("stage") == "finished"


def test_t10_record_conversation_test_cid_isolation(tmp_path, monkeypatch):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    from nucleus import dialogue_process_trace as tr

    class _Snap:
        def __init__(self):
            self.calls = []

        def _get_relationship_type(self, user_name, _x):
            return "blood"

        def append_conversation_memory(self, entry, awareness):
            self.calls.append(entry)

    logs = []
    snap = _Snap()
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda lv, msg, *a, **k: logs.append((str(lv), str(msg)))
    iw._ingest_identity_claims = lambda q, u: None
    iw._get_current_emotion = lambda: "中性"
    iw._conversation_memory = []
    iw._conversation_memory_lock = threading.Lock()
    iw._max_conversation_memory = 100
    iw._context_snapshot = snap
    test_cid = "ctx:web:t10:test"
    tr.mark_test_cid(test_cid, "star")
    iw._record_conversation(
        "测试轮问题", "这是一个足够长的测试回答内容用于验证记忆隔离是否生效。",
        "访客", "direct_answer", 0.9, correlation_id=test_cid)
    assert iw._conversation_memory == [], "测试轮不得写 _conversation_memory"
    assert snap.calls == [], "测试轮不得写 ContextSnapshot"
    assert not any("[A46兜底]" in m for _lv, m in logs), logs
    iw._record_conversation(
        "测试轮问题2", "这是一个足够长的测试回答内容用于验证 is_test 参数隔离。",
        "访客", "direct_answer", 0.9, is_test=True)
    assert iw._conversation_memory == []
    assert snap.calls == []
    # 真实用户轮照常写入 + 保留 A46 现有行为
    real_cid = "ctx:web:t10:real"
    iw._record_conversation(
        "真实用户问题", "这是一个足够长的真实回答内容用于验证真实用户轮仍可写入记忆库。",
        "访客", "direct_answer", 0.9, correlation_id=real_cid)
    assert len(iw._conversation_memory) == 1
    assert len(snap.calls) == 1
    assert any("[A46兜底]" in m for _lv, m in logs), logs


def test_t11_mouth_test_round_skips_knowledge_tts_keeps_reply(monkeypatch):
    from organs.motor.PulseMouth import PulseMouth
    from nucleus import dialogue_process_trace as tr
    from nucleus import reply_history as rh
    _reset_wc(monkeypatch)
    _patch_chat_side_effects(monkeypatch)
    rh.clear_for_tests()

    def _mk_mouth():
        m = PulseMouth.__new__(PulseMouth)
        m._log = lambda *a, **k: None
        m.emits = []
        m._emit = lambda et, payload=None, **k: m.emits.append((et, dict(payload or {})))
        m._filter_personality = lambda t: t
        m._apply_relationship_guidance = lambda text, user_name, guidance, **kw: text
        m._m383_sanitize_final = lambda text, **kw: text
        m._reply_count = 0
        m.expression = None
        m.context_snapshot = None
        m._warm_closings = []
        m.speak_calls = []
        m._speak_tts = lambda t: m.speak_calls.append(t)
        return m

    svc = _mk_chat_svc()
    # 测试轮
    m_test = _mk_mouth()
    test_cid = "ctx:web:t11:test"
    tr.mark_test_cid(test_cid, "star")
    r = m_test._on_speak({
        "content": "测试轮的回复内容，用于验证不写知识也不播报语音。",
        "source": "cortex", "user_name": "星轨",
        "correlation_id": test_cid,
        "session_id": "sess_t11", "actor_role": "star", "is_test": True,
    })
    assert r.get("status") == "replied", r
    ev_types = [et for et, _p in m_test.emits]
    assert MouthEvent.REPLY in ev_types, ev_types
    assert DigestEvent.KNOWLEDGE not in ev_types, ev_types
    assert m_test.speak_calls == [], "测试轮不得调 _speak_tts"
    _reply_payload = [p for et, p in m_test.emits if et == MouthEvent.REPLY][-1]
    svc._on_global_event({"event_type": MouthEvent.REPLY, "payload": _reply_payload})
    _rows_t = WC.pop_replies(since_id=0)
    _a = [x for x in _rows_t if x.get("role") == "assistant"]
    assert _a and _a[-1].get("reply_to") == test_cid, _rows_t
    assert _a[-1].get("session_id") == "sess_t11"
    # 真实轮
    m_real = _mk_mouth()
    real_cid = "ctx:web:t11:real"
    r2 = m_real._on_speak({
        "content": "真实用户的回复内容，应照常进入知识消化与语音播报。",
        "source": "lung", "user_name": "小林", "correlation_id": real_cid,
    })
    assert r2.get("status") == "replied"
    ev_types2 = [et for et, _p in m_real.emits]
    assert DigestEvent.KNOWLEDGE in ev_types2, ev_types2
    assert len(m_real.speak_calls) == 1, m_real.speak_calls
    _reply_payload2 = [p for et, p in m_real.emits if et == MouthEvent.REPLY][-1]
    svc._on_global_event({"event_type": MouthEvent.REPLY, "payload": _reply_payload2})
    _rows_r = WC.pop_replies(since_id=0)
    _a2 = [x for x in _rows_r if x.get("role") == "assistant"]
    assert _a2 and _a2[-1].get("reply_to") == real_cid, _rows_r
