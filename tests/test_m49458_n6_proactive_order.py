# -*- coding: utf-8 -*-
"""493.458 N6：主动消息与主答队列隔离/排序（web_chat.push_reply + chat_service）。"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import functions.chat.chat_service as cs_mod
import functions.web_chat as wc
from nucleus.const import MouthEvent


def test_t01_push_reply_channel_compat_and_auto_proactive(monkeypatch):
    monkeypatch.setattr(wc, "_reply_queue", [])
    monkeypatch.setattr(wc, "_reply_seq", 0)
    wc.push_reply("普通回复", "inner_world", "cid-1")
    wc.push_reply("主动回复", "initiative_topic")
    wc.push_reply("最旧三参", "src", None)
    items = wc.pop_replies()
    assert len(items) == 3
    assert items[0]["channel"] == "reply" and items[0]["reply_to"] == "cid-1"
    assert items[1]["channel"] == "proactive" and items[1]["reply_to"] is None
    assert items[2]["channel"] == "reply" and items[2]["reply_to"] is None
    wc.push_reply("显式channel", "initiative_x", channel="proactive")
    wc.push_reply("带cid主动", "initiative_x", "cid-9")
    items2 = wc.pop_replies()
    assert items2[-2]["channel"] == "proactive" and items2[-2]["reply_to"] is None
    assert items2[-1]["channel"] == "proactive" and items2[-1]["reply_to"] is None


def _mk_cs(monkeypatch, pushed, *, active_cid="", pending_messages=None,
           pending_inner=None, old_stub=False):
    def _fake_push(content, source="", correlation_id=None, is_test=False,
                   session_id="", channel="reply"):
        pushed.append({
            "content": content, "source": source, "correlation_id": correlation_id,
            "is_test": is_test, "session_id": session_id, "channel": channel,
        })
    if old_stub:
        def _old_push(content, source=""):
            pushed.append({"content": content, "source": source})
        monkeypatch.setattr(cs_mod, "_push_reply", _old_push)
    else:
        monkeypatch.setattr(cs_mod, "_push_reply", _fake_push)
    monkeypatch.setattr(cs_mod, "_m188_safe_print", lambda *a, **k: None)
    monkeypatch.setattr("nucleus.dialogue_process_trace.is_test_cid",
                        lambda cid: False, raising=False)
    monkeypatch.setattr("nucleus.self_index.answer_source.record_answer_source_event",
                        lambda *a, **k: None, raising=False)
    monkeypatch.setattr("nucleus.self_index.answer_source.console_prefix",
                        lambda *a, **k: "", raising=False)
    monkeypatch.setattr("nucleus.self_index.answer_source.infer_answer_source",
                        lambda *a, **k: "", raising=False)
    monkeypatch.setattr("nucleus.self_index.fastpath.record_primary_answer",
                        lambda *a, **k: None, raising=False)
    svc = cs_mod.ChatService.__new__(cs_mod.ChatService)
    svc.logs = []
    svc._log = lambda lvl, msg, *a, **k: svc.logs.append(str(msg))
    svc._logger = None
    cortex = SimpleNamespace(
        _active_correlation_id=active_cid,
        _pending_messages=dict(pending_messages or {}),
        _pending_inner_world=dict(pending_inner or {}),
    )
    svc.framework = SimpleNamespace(organs={"大脑皮层": cortex})
    return svc, cortex


def _reply_pulse(content, source, correlation_id="", **extra):
    payload = {"content": content, "source": source,
               "correlation_id": correlation_id, "session_id": "S"}
    payload.update(extra)
    return {"event_type": MouthEvent.REPLY, "payload": payload}


def test_t02_no_active_turn_proactive_immediate_channel(monkeypatch):
    pushed = []
    svc, _cortex = _mk_cs(monkeypatch, pushed, active_cid="")
    svc._on_global_event(_reply_pulse("主动A", "initiative_x"))
    assert pushed == [{"content": "主动A", "source": "initiative_x",
                       "correlation_id": None, "is_test": False,
                       "session_id": "S", "channel": "proactive"}], pushed
    # pending 存在也视为活跃回合：主动消息先入缓冲不直推
    pushed.clear()
    svc2, _ = _mk_cs(monkeypatch, pushed, active_cid="", pending_messages={"cid-p": {}})
    svc2._on_global_event(_reply_pulse("主动B", "initiative_y"))
    assert pushed == []
    assert len(svc2._m49458_proactive_buf()) == 1


def test_t03_active_turn_main_first_then_proactive_fifo(monkeypatch):
    pushed = []
    svc, _cortex = _mk_cs(monkeypatch, pushed, active_cid="cid-1")
    svc._on_global_event(_reply_pulse("主动1", "initiative_a"))
    svc._on_global_event(_reply_pulse("主动2", "initiative_b", is_proactive=True))
    assert pushed == [], pushed
    assert len(svc._m49458_proactive_buf()) == 2
    svc._on_global_event(_reply_pulse("主答", "inner_world", "cid-1"))
    assert [x["content"] for x in pushed] == ["主答", "主动1", "主动2"], pushed
    assert pushed[0]["channel"] == "reply" and pushed[0]["correlation_id"] == "cid-1"
    for item in pushed[1:]:
        assert item["channel"] == "proactive" and item["correlation_id"] is None
    assert len(svc._m49458_proactive_buf()) == 0


def test_t04_buffer_bounded_and_expired_dropped_after_main(monkeypatch):
    pushed = []
    svc, _cortex = _mk_cs(monkeypatch, pushed, active_cid="cid-2")
    for i in range(1, 8):
        svc._on_global_event(_reply_pulse(f"P{i}", "initiative_x"))
    assert len(svc._m49458_proactive_buf()) <= 5
    svc._on_global_event(_reply_pulse("主答", "inner_world", "cid-2"))
    assert pushed[0]["content"] == "主答" and pushed[0]["correlation_id"] == "cid-2"
    assert len(pushed) == 6
    assert [x["content"] for x in pushed[1:]] == ["P3", "P4", "P5", "P6", "P7"]
    # 过期主动消息（>60s）在主答后丢弃且不影响主答
    pushed2 = []
    svc2, _cortex2 = _mk_cs(monkeypatch, pushed2, active_cid="cid-3")
    buf = svc2._m49458_proactive_buf()
    buf.append({"content": "旧主动", "source": "initiative_old",
                "ts": time.time() - 120.0, "is_test": False, "session_id": "S"})
    buf.append({"content": "新主动", "source": "initiative_new",
                "ts": time.time(), "is_test": False, "session_id": "S"})
    svc2._on_global_event(_reply_pulse("主答2", "inner_world", "cid-3"))
    assert [x["content"] for x in pushed2] == ["主答2", "新主动"], pushed2
    assert any("丢弃过期主动消息" in m for m in svc2.logs), svc2.logs


def test_t05_old_two_arg_push_stub_still_works(monkeypatch):
    pushed = []
    svc, _cortex = _mk_cs(monkeypatch, pushed, active_cid="", old_stub=True)
    svc._on_global_event(_reply_pulse("主答", "inner_world", "cid-old"))
    assert any(x.get("content") == "主答" for x in pushed), pushed
