# -*- coding: utf-8 -*-
"""493.466 A190：外审 P0 数据真实性（复盘不读空 + Mouth→Stomach 入库闸补源）。"""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import DigestEvent, HeartEvent, MouthEvent, ReflectionEvent
from nucleus.knowledge.ingest_gate import is_recently_rejected, should_ingest
from organs.brain.PulseReflection import PulseReflection
from organs.body.PulseStomach import PulseStomach
from organs.motor.PulseMouth import PulseMouth


class _SyncField:
    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)


class _SpyCore:
    def __init__(self):
        self.emits = []

    def emit(self, **kw):
        self.emits.append(kw)
        return kw


class _ExpPool:
    def __init__(self):
        self.calls = []

    def record_experience(self, **kw):
        self.calls.append(kw)
        return True


class _Node:
    def __init__(self):
        self.node_id = "node_ref"
        self.value = ""
        self.space_path = ""
        self.evol_level = ""
        self.importance = None
        self.keywords = []
        self.trust = 50.0
        self.created_at = time.time()


class _NodePool:
    def __init__(self):
        self.nodes = []

    def add(self, node):
        self.nodes.append(node)
        return getattr(node, "node_id", "")


def _mk_reflection():
    r = PulseReflection("前额叶")
    r.start()
    field = _SyncField()
    core = _SpyCore()
    r.set_info_field(field)
    r.set_pulse_core(core)
    pool = _ExpPool()
    nodes = _NodePool()
    r.set_experience_pool(pool)
    r.set_node_pool(nodes)
    r.logs = []
    r._log = lambda lv, msg, *a, **k: r.logs.append(str(msg))
    return r, field, core, pool, nodes


# ================================================================ A190-1
def test_t01_reflection_reads_real_speak_content_and_reflects():
    r, field, core, pool, nodes = _mk_reflection()
    from nucleus import reply_history as rh
    cid = "ctx:real:a190_t01"
    rh.register_question(cid, "你是谁", "小林")
    # 与 PulseCortex 真实 SPEAK 一致：只有 content/source/user_name/method/... 无 response/user_input
    payload = {
        "content": "我是曈曈，由多器官组成的脉冲式自我系统。",
        "source": "inner_world",
        "user_name": "小林",
        "method": "knowledge_retrieve",
        "correlation_id": cid,
        "confidence": 0.9,
    }
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": payload})
    assert len(r._reflection_queue) == 1
    rec = r._reflection_queue[0]
    assert rec["response"] == payload["content"]
    assert rec["user_input"] == "你是谁"
    assert r._reflection_count >= 1
    assert len(pool.calls) >= 1 and len(nodes.nodes) == 1
    assert nodes.nodes[0].space_path.startswith("/反思/对话复盘")


def test_t02_reflection_empty_response_not_enqueued_no_success_experience():
    r, field, core, pool, nodes = _mk_reflection()
    # 空 content / 空 payload：不入队、不写经验/节点、不写成功经验
    for payload in ({"content": "", "correlation_id": "ctx:real:a190_empty1"},
                    {"content": "   \n ", "correlation_id": "ctx:real:a190_empty2"},
                    {"correlation_id": "ctx:real:a190_empty3"}):
        r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": payload})
    assert r._reflection_queue == []
    assert pool.calls == [] and nodes.nodes == []
    assert r._reflection_count == 0
    # 直接调 _analyze_interaction 空 response 也不得高分/写成功经验
    res = r._analyze_interaction({"user_input": "你是谁", "response": "   ",
                                  "reasoning_path": "unknown", "user_name": "小林"})
    assert res.get("invalid") is True and res.get("quality_score") == 0.0
    assert res.get("has_issues") is True
    assert pool.calls == [] and nodes.nodes == []
    # 非空回复仍照常复盘并产出 issues 计数
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "content": "这是一个正常且足够长的回复内容用于复盘分析。",
        "correlation_id": "ctx:real:a190_ok", "user_name": "小林"}})
    assert r._reflection_count == 1
    assert len(pool.calls) == 1


def test_t03_reflection_process_queue_skips_blank_record_defensive():
    r, field, core, pool, nodes = _mk_reflection()
    # 手工塞一条空 response 老格式记录（防绕过入口）也跳过评分/经验
    with r._lock:
        r._reflection_queue.append({
            "timestamp": time.time(), "user_input": "q", "response": "",
            "reasoning_path": "unknown", "user_name": "u",
            "correlation_id": "ctx:real:a190_manual", "is_test": False,
            "reflected": False,
        })
    out = r._process_queue()
    assert out.get("processed") == 0
    assert pool.calls == [] and nodes.nodes == []
    assert r._reflection_queue[0].get("reflected") is True


# ================================================================ A190-2
def test_t04_mouth_emits_digest_with_source_assistant():
    m = PulseMouth(organ_name="嘴巴")
    m.emits = []
    m.logs = []
    m._log = lambda lvl, msg, *a, **k: m.logs.append(str(msg))
    m._emit = lambda et, payload=None, **k: m.emits.append((et, dict(payload or {}), k))
    m._speak_tts = lambda t: None
    content = "光合作用把太阳光能转化为有机物中的化学能。"
    r = m.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "content": content, "source": "inner_world", "user_name": "小林",
        "correlation_id": "ctx:real:a190_mouth"}})
    assert r and r.get("status") == "replied", r
    kn = [p for et, p, _k in m.emits if et == DigestEvent.KNOWLEDGE]
    assert len(kn) == 1, m.emits
    assert kn[0].get("source") == "assistant", kn[0]
    assert kn[0].get("source_organ") == "嘴巴"
    assert kn[0].get("content") == content


def test_t05_stomach_rejects_mouth_assistant_and_accepts_external():
    # should_ingest 兼容旧调用 + source_organ 双查
    assert should_ingest("光合作用把太阳光能转化为有机物中的化学能。",
                         source="assistant")[1] == "SRC"
    assert should_ingest("光合作用把太阳光能转化为有机物中的化学能。",
                         source_organ="嘴巴") == (False, "SRC")
    assert should_ingest("光合作用把太阳光能转化为有机物中的化学能。",
                         source_organ="mouth") == (False, "SRC")
    assert should_ingest("请记住我女儿叫小雨", source_organ="嘴巴") == (False, "SRC")
    assert should_ingest("光合作用把太阳光能转化为有机物中的化学能。",
                         source="web", source_organ="耳朵") == (True, "OK")
    # 真实事件链：Mouth 发出 payload → Stomach 入口拒收，不产生知识节点
    m = PulseMouth(organ_name="嘴巴")
    m.emits = []
    m._log = lambda *a, **k: None
    m._emit = lambda et, payload=None, **k: m.emits.append((et, dict(payload or {}), k))
    m._speak_tts = lambda t: None
    content = "A190专用测试陈述：光合作用把太阳光能转化为有机物中的化学能。"
    m.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "content": content, "source": "inner_world", "user_name": "小林",
        "correlation_id": "ctx:real:a190_chain"}})
    kn = [p for et, p, _k in m.emits if et == DigestEvent.KNOWLEDGE][0]
    assert kn.get("source") == "assistant"

    class _FakeField:
        def __init__(self):
            self.tasks = []
            self.published = []

        def submit_adaptive_task(self, *a, **k):
            self.tasks.append((a, k))
            return True

        def publish(self, pulse):
            self.published.append(pulse)

    st = PulseStomach(organ_name="胃")
    st._log = lambda *a, **k: None
    st.info_field = _FakeField()
    st.node_pool = _NodePool()
    # 绕过自适应节流，只测入库闸真实分支
    import nucleus.runtime_metrics as rm
    _old_get = rm.get_adaptive_controller
    class _Ctrl:
        def register(self, *a, **k): return None
        def should_execute(self, *a, **k): return True
    rm.get_adaptive_controller = lambda: _Ctrl()
    try:
        res = st.on_pulse({"event_type": DigestEvent.KNOWLEDGE, "payload": kn})
    finally:
        rm.get_adaptive_controller = _old_get
    assert res == {"status": "rejected", "reason": "SRC"}, res
    assert st.info_field.tasks == []
    assert is_recently_rejected(content) is True
    # 清理本测试写入的全局拒收登记，避免污染其它按内容判定的测试
    import nucleus.knowledge.ingest_gate as _IG
    _IG._REJECTED_CONTENT.pop(content[:500], None)
    # 正常外部知识（source=web, source_organ=耳朵）仍可进入消化任务
    st2 = PulseStomach(organ_name="胃")
    st2._log = lambda *a, **k: None
    st2.info_field = _FakeField()
    rm.get_adaptive_controller = lambda: _Ctrl()
    try:
        res2 = st2.on_pulse({"event_type": DigestEvent.KNOWLEDGE, "payload": {
            "content": "光合作用把太阳光能转化为有机物中的化学能。",
            "source_organ": "耳朵", "source": "web", "trigger_reason": "chat.conversation",
            "correlation_id": "ctx:real:a190_web"}})
    finally:
        rm.get_adaptive_controller = _old_get
    assert res2 and res2.get("status") == "queued", res2
    assert len(st2.info_field.tasks) == 1
