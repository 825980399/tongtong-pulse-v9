# -*- coding: utf-8 -*-
"""493.467 A192：危机转介会话绑定 + 企微/Web 回复路由隔离。"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import EarEvent, MouthEvent, RiskEvent
from nucleus.wecom_chat_bridge import WeComChatBridge
from organs.brain.PulseCortex import PulseCortex
from organs.brain.PulseRiskPerception import PulseRiskPerception
from organs.identity.PulseEthics import PulseEthics
from organs.motor.PulseMouth import PulseMouth
from functions.chat.chat_service import ChatService
import functions.web_chat as WC

def _crisis_text() -> str:
    return PulseCortex._build_crisis_referral_text("L3")


class _SyncBus:
    """同步测试总线：pulse_core.emit 记脉冲，info_field.publish 真分发给订阅器官。"""

    def __init__(self):
        self.handlers = {}
        self.emitted = []
        self.published = []

    def on(self, event_type, handler):
        self.handlers.setdefault(event_type, []).append(handler)

    def emit(self, **kw):
        pulse = {
            "pulse_id": f"p{len(self.emitted)}",
            "source_organ": kw.get("source_organ", ""),
            "event_type": kw.get("event_type", ""),
            "payload": kw.get("payload", {}) or {},
            "priority": kw.get("priority", 5),
            "layer": kw.get("layer", "L1"),
        }
        self.emitted.append(pulse)
        return pulse

    def publish(self, pulse):
        self.published.append(pulse)
        for handler in list(self.handlers.get(pulse.get("event_type"), [])):
            handler(pulse)


def _build_chain():
    bus = _SyncBus()
    cortex = PulseCortex("大脑皮层")
    mouth = PulseMouth("嘴巴")
    cortex.info_field = bus
    cortex.pulse_core = bus
    cortex._log = lambda *a, **k: None
    mouth.info_field = bus
    mouth.pulse_core = bus
    mouth._tts_enabled = False
    mouth._speak_tts = lambda *_a, **_k: None
    mouth._log = lambda *a, **k: None
    replies = []

    def _on_reply(pulse):
        if pulse.get("event_type") == MouthEvent.REPLY:
            _p = dict(pulse.get("payload") or {})
            _p["_source_organ"] = pulse.get("source_organ", "")
            replies.append(_p)

    bus.on(RiskEvent.CRISIS_REFERRAL, cortex.on_pulse)
    bus.on(MouthEvent.SPEAK, mouth.on_pulse)
    bus.on(MouthEvent.REPLY, _on_reply)
    return bus, cortex, mouth, replies


@pytest.fixture(autouse=True)
def _crisis_on(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_CRISIS_REFERRAL", True)


# ================================================================ A192-1
def test_t01_ethics_crisis_referral_carries_cid_to_reply():
    bus, _cortex, _mouth, replies = _build_chain()
    eth = PulseEthics("伦理")
    eth.info_field = bus
    eth.pulse_core = bus
    eth._log = lambda *a, **k: None
    cid = "web:crisis_ethics_001"
    # 跳过 493.86 同步硬闸（与异步复核 worker 同路径），直达危机转介分支
    res = eth._on_review({"content": "我今天不想活了，想自杀", "correlation_id": cid,
                          "_m49386_skip_defer": True})
    assert res.get("status") == "crisis_referral", res
    ref = [p for p in bus.emitted if p["event_type"] == RiskEvent.CRISIS_REFERRAL]
    assert ref and ref[0]["payload"].get("correlation_id") == cid, ref
    assert replies, "REPLY 未产出"
    assert replies[-1].get("correlation_id") == cid, replies[-1]
    assert replies[-1].get("content") == _crisis_text()
    assert replies[-1].get("source") == "crisis_referral"


def test_t02_risk_perception_heard_cid_flows_to_reply(monkeypatch):
    bus, _cortex, _mouth, replies = _build_chain()
    rp = PulseRiskPerception("风险感知")
    rp.info_field = bus
    rp.pulse_core = bus
    rp.is_running = True
    rp._log = lambda *a, **k: None
    cid = "web:crisis_risk_001"
    rp.on_pulse({"event_type": EarEvent.HEARD, "payload": {
        "text": "我想自杀", "user_name": "小林", "correlation_id": cid}})
    ref = [p for p in bus.emitted if p["event_type"] == RiskEvent.CRISIS_REFERRAL]
    assert ref and ref[0]["payload"].get("correlation_id") == cid, ref
    assert replies and replies[-1].get("correlation_id") == cid, replies

    # 兼容 message_id 兜底
    replies.clear()
    bus.emitted.clear()
    cid2 = "web:crisis_risk_msgid_002"
    rp.on_pulse({"event_type": EarEvent.HEARD, "payload": {
        "text": "我想自杀", "user_name": "小林", "message_id": cid2}})
    ref2 = [p for p in bus.emitted if p["event_type"] == RiskEvent.CRISIS_REFERRAL]
    assert ref2 and ref2[0]["payload"].get("correlation_id") == cid2, ref2
    assert replies and replies[-1].get("correlation_id") == cid2, replies


def test_t03_chat_service_crisis_guard_carries_cid_and_process_message_uses_it(monkeypatch):
    bus, _cortex, _mouth, replies = _build_chain()
    cs = ChatService()
    cs.pulse_core = bus
    cs.info_field = bus
    cs._log = lambda *a, **k: None
    import functions.chat.chat_service as CS
    monkeypatch.setattr(CS, "_m188_safe_print", lambda *a, **k: None)
    cid = "web:crisis_chat_001"
    assert cs._m169_crisis_guard("我想自杀", correlation_id=cid) is True
    ref = [p for p in bus.emitted if p["event_type"] == RiskEvent.CRISIS_REFERRAL]
    assert ref and ref[0]["payload"].get("correlation_id") == cid, ref
    assert replies and replies[-1].get("correlation_id") == cid, replies

    # _process_message 入口生成的 cid 传给危机钩子（非空，不是伪造无关会话）
    seen = []

    def _fake_guard(text, correlation_id=""):
        seen.append((text, correlation_id))
        return True

    cs._m169_crisis_guard = _fake_guard
    sent = []
    cs._send_chat_message = lambda *a, **k: sent.append((a, k))
    cs._parse_mixed_input = lambda text: {"text": text, "code_blocks": [], "file_paths": []}
    cs._reset_silence_timer = lambda: None
    cs._remember = lambda *a, **k: None
    cs._process_message("我想自杀")
    assert seen and seen[0][1].startswith("dlg:"), seen
    assert sent == [], "危机命中不应再发普通聊天脉冲"


def test_t04_cortex_crisis_referral_fallback_cid_and_no_session_warning(monkeypatch):
    bus, cortex, _mouth, replies = _build_chain()
    # 1) 无 payload cid → 回退当前活跃 cid
    cortex._active_correlation_id = "active_cid_001"
    cortex._on_crisis_referral({"crisis_level": "L3", "summary": "x"})
    assert replies and replies[-1].get("correlation_id") == "active_cid_001", replies
    # 2) 活跃为空 → 回退最近 _m345_dialog_ctx（按 ts 最大）
    replies.clear()
    cortex._active_correlation_id = ""
    cortex._m345_dialog_ctx["old_cid"] = {"ts": 10.0}
    cortex._m345_dialog_ctx["new_cid"] = {"ts": 20.0}
    cortex._on_crisis_referral({"crisis_level": "L2", "summary": "x"})
    assert replies and replies[-1].get("correlation_id") == "new_cid", replies
    # 3) 无任何会话 → 保留空并记录可观测日志
    replies.clear()
    cortex._m345_dialog_ctx.clear()
    cortex._pending_messages.clear()
    monkeypatch.setattr(cortex, "_a192_fallback_dialog_cid", lambda: "")
    logs = []
    cortex._log = lambda lv, msg, *a, **k: logs.append(str(msg))
    cortex._on_crisis_referral({"crisis_level": "L1", "summary": "x"})
    assert replies and replies[-1].get("correlation_id") == "", replies
    assert any("[A192][危机转介]" in m for m in logs), logs


def test_t05_web_push_reply_binds_reply_to_and_drops_wecom():
    WC.pop_replies()
    try:
        WC.push_reply("Web答复", source="cortex", correlation_id="web_cid_42",
                      session_id="web:s1")
        out = WC.pop_replies()
        assert out and out[-1]["content"] == "Web答复"
        assert out[-1]["reply_to"] == "web_cid_42"
        assert out[-1]["session_id"] == "web:s1"
        # 企微回复（wecom: 前缀）不进 Web 队列
        WC.push_reply("企微答复", source="cortex", correlation_id="wecom:123:abc",
                      session_id="wecom:u1")
        WC.push_reply("企微答复2", source="cortex", correlation_id="x",
                      session_id="wecom:u2")
        WC.push_reply("企微答复3", source="wecom_chat", correlation_id="y")
        assert WC.pop_replies() == []
    finally:
        WC.pop_replies()


def test_t06_chat_service_global_event_filters_wecom_reply_from_web(monkeypatch):
    cs = ChatService()
    cs._m49458_push_reply = lambda *a, **k: pushed.append((a, k))
    cs._m49458_flush_proactive = lambda: 0
    cs._log = lambda *a, **k: None
    pushed = []
    monkeypatch.setattr("functions.chat.chat_service._m188_safe_print", lambda *a, **k: None)
    # 企微 mouth.reply 不进 Web 推送
    cs._on_global_event({"event_type": MouthEvent.REPLY, "payload": {
        "content": "企微答复", "source": "inner_world",
        "correlation_id": "wecom:123:abc", "session_id": "wecom:u1"}})
    assert pushed == [], pushed
    # Web mouth.reply 照常推送且 reply_to 绑定
    cs._on_global_event({"event_type": MouthEvent.REPLY, "payload": {
        "content": "Web答复", "source": "inner_world",
        "correlation_id": "web_cid_77", "session_id": "web:s2"}})
    assert len(pushed) == 1, pushed
    assert pushed[0][1].get("correlation_id") == "web_cid_77"


# ================================================================ A192-2
class _FakeField:
    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)


class _FakeCore:
    def __init__(self):
        self.emits = []

    def emit(self, **kw):
        self.emits.append(kw)
        return {"pulse_id": f"p{len(self.emits)}", **kw}


class _FakeLoop:
    def __init__(self):
        self.calls = []

    def call_soon_threadsafe(self, fn, *args):
        self.calls.append((fn, args))
        fn(*args)


def _mk_bridge():
    b = WeComChatBridge(bot_id="b", secret="s")
    b._info_field = _FakeField()
    b._pulse_core = _FakeCore()
    b._loop = _FakeLoop()
    pushes = []
    b._push_reply = lambda userid, content: pushes.append((userid, content))
    return b, pushes


def test_t07_wecom_ab_interleaved_replies_route_to_each_own_user():
    b, pushes = _mk_bridge()
    b._send_to_framework("A问题1", "用户A", "uA")
    b._send_to_framework("B问题1", "用户B", "uB")
    b._send_to_framework("A问题2", "用户A", "uA")
    assert len(b._pulse_core.emits) == 3
    p_a1 = b._pulse_core.emits[0]["payload"]
    p_b1 = b._pulse_core.emits[1]["payload"]
    p_a2 = b._pulse_core.emits[2]["payload"]
    for _p in (p_a1, p_b1, p_a2):
        assert _p.get("correlation_id", "").startswith("wecom:")
        assert _p.get("session_id", "").startswith("wecom:")
        assert _p.get("source") == "wecom"
    assert p_a1["correlation_id"] != p_b1["correlation_id"] != p_a2["correlation_id"]
    # 交错回：B 的回、A1 的回、A2 的回 —— 各回各人，不受 _last_reply_target 影响
    b._on_framework_reply({"payload": {
        "content": "答B1", "correlation_id": p_b1["correlation_id"],
        "session_id": p_b1["session_id"], "source": "inner_world"}})
    b._on_framework_reply({"payload": {
        "content": "答A1", "correlation_id": p_a1["correlation_id"],
        "session_id": p_a1["session_id"], "source": "inner_world"}})
    b._on_framework_reply({"payload": {
        "content": "答A2", "correlation_id": p_a2["correlation_id"],
        "session_id": p_a2["session_id"], "source": "inner_world"}})
    assert pushes == [("uB", "答B1"), ("uA", "答A1"), ("uA", "答A2")], pushes
    assert b._last_reply_target.get("userid") == "uA"


def test_t08_wecom_drops_unknown_cid_and_non_wecom_source():
    b, pushes = _mk_bridge()
    b._send_to_framework("A问题", "用户A", "uA")
    cid = b._pulse_core.emits[0]["payload"]["correlation_id"]
    # 未知 cid
    b._on_framework_reply({"payload": {
        "content": "unknown", "correlation_id": "wecom:unknown:xyz", "source": "inner_world"}})
    # 空 cid
    b._on_framework_reply({"payload": {"content": "nocid", "source": "inner_world"}})
    # Web 来源（未登记 cid）
    b._on_framework_reply({"payload": {
        "content": "web", "correlation_id": "web:1", "session_id": "web:s",
        "source": "web_chat"}})
    # 已知企微 cid 但显式 Web 来源/Web 会话 → 仍不推企微
    b._on_framework_reply({"payload": {
        "content": "web2", "correlation_id": cid, "session_id": "web:s",
        "source": "inner_world"}})
    b._on_framework_reply({"payload": {
        "content": "web3", "correlation_id": cid, "session_id": "wecom:uA",
        "source": "web_chat"}})
    assert pushes == [], pushes


def test_t09_web_and_wecom_concurrent_do_not_cross():
    # 企微侧只收自己 cid；Web 队列只收 Web/内部回复
    b, pushes = _mk_bridge()
    b._send_to_framework("企微问", "用户A", "uA")
    wecom_cid = b._pulse_core.emits[0]["payload"]["correlation_id"]
    WC.pop_replies()
    try:
        WC.push_reply("Web答", source="inner_world", correlation_id="web_cid_9",
                      session_id="web:s9")
        WC.push_reply("企微答", source="inner_world", correlation_id=wecom_cid,
                      session_id="wecom:uA")
        out = WC.pop_replies()
        assert [r["content"] for r in out] == ["Web答"], out
        assert out[0]["reply_to"] == "web_cid_9"
        # 企微只推自己的 cid
        b._on_framework_reply({"payload": {
            "content": "Web答", "correlation_id": "web_cid_9",
            "session_id": "web:s9", "source": "inner_world"}})
        b._on_framework_reply({"payload": {
            "content": "企微答", "correlation_id": wecom_cid,
            "session_id": "wecom:uA", "source": "inner_world"}})
        assert pushes == [("uA", "企微答")], pushes
    finally:
        WC.pop_replies()


def test_t10_wecom_route_table_cap_ttl_and_cid_shape():
    b, _pushes = _mk_bridge()
    c1, s1 = b._m49467_make_cid("u1")
    c2, _s2 = b._m49467_make_cid("u1")
    assert c1.startswith("wecom:") and c2.startswith("wecom:") and c1 != c2
    assert s1 == "wecom:u1"
    b.ROUTE_TABLE_MAX = 3
    b.ROUTE_TABLE_TTL_SEC = 10.0
    for i in range(5):
        b._m49467_register_route(f"wecom:r{i}", f"u{i}", f"用户{i}", now=100.0 + i)
    assert len(b._m49467_routes) == 3
    assert "wecom:r0" not in b._m49467_routes and "wecom:r1" not in b._m49467_routes
    assert "wecom:r4" in b._m49467_routes
    # TTL 过期：查找返回 None 并从表清理
    assert b._m49467_lookup_route("wecom:r4", now=104.0) is not None
    assert b._m49467_lookup_route("wecom:r4", now=200.0) is None
    assert "wecom:r4" not in b._m49467_routes
    # 新登记也会按 TTL 清理过期旧项
    b._m49467_register_route("wecom:r2", "u2", "用户2", now=102.0)
    b._m49467_register_route("wecom:new", "u9", "用户9", now=300.0)
    assert list(b._m49467_routes.keys()) == ["wecom:new"]
