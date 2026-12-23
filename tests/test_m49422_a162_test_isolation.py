# -*- coding: utf-8 -*-
"""★493.422 A162：测试轮知识消化/复盘与内部状态隔离（T01~T08）。

全部真实调用目标方法/真实事件入口；涉及经验池/节点池/事件均用 tmp/mock，不写生产 data。
测试 cid 用 dialogue_process_trace.mark_test_cid 登记；不看问题文本关键词。
"""
from __future__ import annotations

import sys
import os
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus import dialogue_process_trace as tr
from nucleus._silent_except import silent_exc
from nucleus.const import (
    ChatEvent,
    DigestEvent,
    EarEvent,
    HeartEvent,
    InterestEvent,
    KnowledgeEvent,
    LogLevel,
    MouthEvent,
    NarrativeEvent,
    ReflectionEvent,
)


def _reset_test_cids():
    try:
        with tr._M420_TEST_CIDS_LOCK:
            tr._M420_TEST_CIDS.clear()
    except Exception as _e_rc:
        silent_exc(_e_rc, where="test_m49422::reset_test_cids", level="debug")


@pytest.fixture(autouse=True)
def _clean_test_cids():
    _reset_test_cids()
    yield
    _reset_test_cids()


def _mark(cid, role="star"):
    tr.mark_test_cid(cid, role)


# ==================================================================== T01/T02 耳朵
def _mk_ears():
    from organs.senses.PulseEars import PulseEars
    e = PulseEars("耳朵")
    logs = []
    emits = []
    e._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    e._emit = lambda et, payload=None, **kw: emits.append((et, dict(payload or {})))
    return e, logs, emits


def test_t01_ears_test_cid_and_is_test_skip_knowledge_digest():
    # 1) mark_test_cid + 中性问题（不含“测试”关键词）
    e, logs, emits = _mk_ears()
    cid = "ctx:web:m49422t01:star"
    _mark(cid)
    r = e.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "请确认本周值班安排", "user_name": "星轨", "correlation_id": cid,
    }})
    assert r.get("status") == "detected", r
    assert not any(et == DigestEvent.KNOWLEDGE for et, _ in emits), emits
    _sk = [(lv, m) for lv, m in logs if "[A162][测试隔离]" in m]
    assert _sk and cid[:24] in _sk[-1][1], logs
    assert all(lv == LogLevel.DEBUG for lv, _m in _sk), _sk
    # 2) is_test=True 但无 mark 的同样跳过
    e2, logs2, emits2 = _mk_ears()
    cid2 = "ctx:web:m49422t01b:unmarked"
    r2 = e2.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "请确认本周值班安排", "user_name": "星轨",
        "correlation_id": cid2, "is_test": True,
    }})
    assert r2.get("status") == "detected", r2
    assert not any(et == DigestEvent.KNOWLEDGE for et, _ in emits2), emits2
    assert any("[A162][测试隔离]" in m and cid2[:24] in m for _lv, m in logs2), logs2


def test_t02_ears_real_cid_emits_knowledge_once_with_correlation_id():
    e, _logs, emits = _mk_ears()
    cid = "ctx:real:m49422t02"
    r = e.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "请确认本周值班安排", "user_name": "星轨", "correlation_id": cid,
    }})
    assert r.get("status") == "detected", r
    _kn = [(et, p) for et, p in emits if et == DigestEvent.KNOWLEDGE]
    assert len(_kn) == 1, emits
    _p = _kn[0][1]
    assert _p.get("correlation_id") == cid, _p
    assert _p.get("is_test") is False, _p
    assert _p.get("content") == "请确认本周值班安排"


# ==================================================================== T03 胃防御
class _CtrlSpy:
    def __init__(self):
        self.registered = []
        self.checks = []
        self._first = True

    def register(self, name, interval):
        self.registered.append((name, interval))

    def should_execute(self, name, now=None):
        self.checks.append(name)
        if self._first:
            self._first = False
            return True
        return False


def _mk_stomach():
    from organs.body.PulseStomach import PulseStomach
    s = PulseStomach("胃")
    logs = []
    calls = []
    s._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    s._on_digest_knowledge = lambda payload: (
        calls.append(dict(payload)) or {"status": "digested", "content": payload.get("content")}
    )
    return s, logs, calls


def test_t03_stomach_test_payload_ignored_without_consuming_throttle(monkeypatch):
    import nucleus.runtime_metrics as rm
    spy = _CtrlSpy()
    monkeypatch.setattr(rm, "get_adaptive_controller", lambda: spy)
    s, logs, calls = _mk_stomach()
    cid = "ctx:web:m49422t03:star"
    _mark(cid)
    r = s.on_pulse({"event_type": DigestEvent.KNOWLEDGE, "payload": {
        "content": "请确认本周值班安排", "source_organ": "耳朵",
        "trigger_reason": "chat.conversation", "correlation_id": cid,
    }})
    assert r == {"status": "ignored_test"}, r
    assert calls == [] and spy.registered == [] and spy.checks == [], (calls, spy.registered, spy.checks)
    _sk = [(lv, m) for lv, m in logs if "[A162][测试隔离]" in m]
    assert _sk and cid[:24] in _sk[-1][1] and all(lv == LogLevel.DEBUG for lv, _m in _sk), logs
    # is_test=True 无 cid（含 KnowledgeEvent.RAW 入口）
    r0 = s.on_pulse({"event_type": KnowledgeEvent.RAW, "payload": {
        "content": "测试原文", "is_test": True, "text": "测试原文",
    }})
    assert r0 == {"status": "ignored_test"}, r0
    assert calls == [] and spy.checks == []
    # 随后真实 payload 仍正常处理（测试轮未占用 30s 窗口）
    rr = s.on_pulse({"event_type": DigestEvent.KNOWLEDGE, "payload": {
        "content": "胃通过胃酸和蠕动消化食物。", "source_organ": "耳朵",
        "trigger_reason": "chat.conversation", "correlation_id": "ctx:real:m49422t03",
    }})
    assert rr and rr.get("status") == "digested", rr
    assert len(calls) == 1 and spy.checks == ["stomach_digest"], (calls, spy.checks)
    assert spy.registered == [("stomach_digest", 30)], spy.registered
    # 真实轮第二次立即被 30s 节流吞掉（证节流真实生效且只被真实轮消费）
    rr2 = s.on_pulse({"event_type": DigestEvent.KNOWLEDGE, "payload": {
        "content": "真实第二句内容", "correlation_id": "ctx:real:m49422t03b",
    }})
    assert rr2 is None, rr2
    assert len(calls) == 1 and len(spy.checks) == 2


# ==================================================================== T04 InnerWorld 收口
class _NodePool:
    def __init__(self):
        self.nodes = []

    def add(self, node):
        self.nodes.append(node)
        return getattr(node, "node_id", "")

    def query(self, evol_level=None, limit=100, **kw):
        out = []
        for n in self.nodes:
            if evol_level and getattr(n, "evol_level", None) != evol_level:
                continue
            out.append(n)
        return out[:limit]


def _mk_iw_core(pool, logs, emits, called, core_answer, core_status):
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = pool
    iw._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    iw._emit = lambda et, payload=None, **kw: emits.append((et, dict(payload or {})))
    iw._sanitize_answer = lambda s: str(s or "")

    def _build(p):
        return SimpleNamespace(question=p.get("question", ""),
                               correlation_id=p.get("correlation_id", ""),
                               payload=p, user_name=p.get("user_name", "星轨"))

    iw._ir_build_context = _build
    iw._m456_reset_pending = lambda: None
    iw._m457_begin_request = lambda c: None
    iw._m456_request_core = lambda c, p: {"answer": core_answer, "status": core_status}
    iw._m456_attach_hypotheses = lambda r, c: r
    iw._m49388_self_refute = lambda r, c: r

    _orig_gap = iw._m269_record_gap
    _orig_exp = iw._m269_write_experience

    def _gap(q, reason):
        called["gap"] += 1
        return _orig_gap(q, reason)

    def _exp(*a, **k):
        called["exp"] += 1
        return _orig_exp(*a, **k)

    iw._m269_record_gap = _gap
    iw._m269_write_experience = _exp
    return iw


def test_t04_inner_world_test_turn_skips_gap_and_experience_real_still_writes(monkeypatch):
    import nucleus.dialog_latency_trace as dlt
    monkeypatch.setattr(dlt, "record", lambda *a, **k: None)
    pool = _NodePool()
    logs = []
    emits = []
    called = {"gap": 0, "exp": 0}
    q = "请确认本周值班安排"
    iw = _mk_iw_core(pool, logs, emits, called, "这个问题我还需要再想想", "no_answer")
    # 1) 测试 cid（mark_test_cid）无答案收口
    cid = "ctx:web:m49422t04:star"
    _mark(cid)
    res = iw._on_inference_request({"question": q, "user_name": "星轨", "correlation_id": cid})
    assert called["gap"] == 0 and called["exp"] == 0, called
    assert "gap_node_id" not in res, res
    assert pool.nodes == [], pool.nodes
    _sk = [m for lv, m in logs if "[A162][测试隔离]" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, m in logs if "[A162][测试隔离]" in m), logs
    # 2) payload.is_test=True 无 mark 的无答案收口
    cid2 = "ctx:web:m49422t04b:unmarked"
    res2 = iw._on_inference_request({"question": q, "user_name": "星轨",
                                     "correlation_id": cid2, "is_test": True})
    assert called["gap"] == 0 and called["exp"] == 0
    assert "gap_node_id" not in res2 and pool.nodes == []
    # 3) 测试轮有答案收口：不写应答经验
    iw_ans = _mk_iw_core(pool, logs, emits, called, "请于周四前确认值班安排。", "experience_replay")
    res3 = iw_ans._on_inference_request({"question": q, "user_name": "星轨",
                                         "correlation_id": cid, "is_test": True})
    assert called["exp"] == 0 and called["gap"] == 0, called
    assert pool.nodes == [], pool.nodes
    assert "请于周四前确认值班安排" in str(res3.get("answer")), res3
    # 4) 真实轮同路径：无答案仍记缺口并写 gap_node_id；有答案仍写应答经验
    real_cid = "ctx:real:m49422t04"
    pool2 = _NodePool()
    logs2 = []
    emits2 = []
    called2 = {"gap": 0, "exp": 0}
    iw_real = _mk_iw_core(pool2, logs2, emits2, called2, "这个问题我还需要再想想", "no_answer")
    res4 = iw_real._on_inference_request({"question": q, "user_name": "星轨",
                                          "correlation_id": real_cid})
    assert called2["gap"] == 1, called2
    assert res4.get("gap_node_id"), res4
    _gaps = [n for n in pool2.nodes if str(getattr(n, "space_path", "")) == "/学习缺口"]
    assert len(_gaps) == 1, [(getattr(n, "space_path", ""), getattr(n, "value", "")) for n in pool2.nodes]
    iw_real2 = _mk_iw_core(pool2, logs2, emits2, called2, "请于周四前确认值班安排。", "ok")
    res5 = iw_real2._on_inference_request({"question": q, "user_name": "星轨",
                                           "correlation_id": "ctx:real:m49422t04b"})
    assert called2["exp"] == 1, called2
    _exps = [n for n in pool2.nodes if str(getattr(n, "space_path", "")).startswith("/经验/应答")]
    assert len(_exps) == 1, [(getattr(n, "space_path", ""), getattr(n, "value", "")) for n in pool2.nodes]
    assert res5.get("answer")


# ==================================================================== T05 InnerWorld 兜底消化
def test_t05_inner_world_contemplation_fallback_digest_skipped_for_test(monkeypatch):
    from organs.brain.PulseInnerWorld import PulseInnerWorld

    def _mk():
        iw = PulseInnerWorld.__new__(PulseInnerWorld)
        iw.organ_name = "内在世界"
        logs = []
        emits = []
        iw._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
        iw._emit = lambda et, payload=None, **kw: emits.append((et, dict(payload or {})))
        iw.node_pool = object()
        iw._inference_count = 0
        iw._is_suitable_for_search = lambda _t: True
        iw._is_opinion_statement = lambda _q: True
        iw._contemplative_reason = lambda _q: None
        iw._enhance_answer = lambda **k: k.get("answer", "")
        iw._cache_inference = lambda *a, **k: None
        return iw, logs, emits

    def _ctx(cid, is_test=None):
        payload = {"correlation_id": cid}
        if is_test is not None:
            payload["is_test"] = is_test
        return SimpleNamespace(
            question="请确认本周值班安排", user_name="星轨", correlation_id=cid,
            payload=payload, search_query="请确认本周值班安排",
            fallback_tools=[], tool_requested=True, _question_complexity=0.5,
            empathetic_note="", _memory_context={}, _strategy_context={})

    # 测试 cid + mark
    iw, logs, emits = _mk()
    cid = "ctx:web:m49422t05:star"
    _mark(cid)
    out = iw._ir_try_deep_search_exec(_ctx(cid), True, "")
    assert out and out.get("status") == "contemplation_match", out
    assert not any(et == DigestEvent.KNOWLEDGE for et, _ in emits), emits
    _sk = [(lv, m) for lv, m in logs if "[A162][测试隔离]" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), logs
    # 无 mark 但 is_test=True
    iw2, logs2, emits2 = _mk()
    cid2 = "ctx:web:m49422t05b:unmarked"
    out2 = iw2._ir_try_deep_search_exec(_ctx(cid2, is_test=True), True, "")
    assert out2 and out2.get("status") == "contemplation_match", out2
    assert not any(et == DigestEvent.KNOWLEDGE for et, _ in emits2), emits2
    assert any("[A162][测试隔离]" in m and cid2[:24] in m for _lv, m in logs2), logs2
    # 真实轮仍发射 DigestEvent.KNOWLEDGE
    iw3, _logs3, emits3 = _mk()
    out3 = iw3._ir_try_deep_search_exec(_ctx("ctx:real:m49422t05"), True, "")
    assert out3 and out3.get("status") == "contemplation_match", out3
    _kn = [p for et, p in emits3 if et == DigestEvent.KNOWLEDGE]
    assert len(_kn) == 1, emits3
    assert _kn[0].get("trigger_reason") == "contemplation.fallback"


# ==================================================================== T06 前额叶复盘
class _SpyField:
    def __init__(self):
        self.published = []
        self.tasks = []

    def publish(self, pulse):
        self.published.append(pulse)

    def submit_adaptive_task(self, func, task_name="", priority="normal"):
        self.tasks.append(func)
        return True


class _SpyCore:
    def emit(self, source_organ, event_type, payload, priority=5, layer="L1", **kw):
        return {
            "pulse_id": f"pulse:{event_type}:{len(source_organ)}",
            "source_organ": source_organ,
            "event_type": event_type,
            "payload": payload,
            "priority": priority,
            "layer": layer,
        }


class _ExpPool:
    def __init__(self):
        self.calls = []

    def record_experience(self, **kw):
        self.calls.append(kw)
        return True


def _mk_reflection(field=None, core=None):
    from organs.brain.PulseReflection import PulseReflection
    r = PulseReflection("前额叶")
    r.start()
    if field is not None:
        r.set_info_field(field)
    if core is not None:
        r.set_pulse_core(core)
    pool = _ExpPool()
    nodes = _NodePool()
    r.set_experience_pool(pool)
    r.set_node_pool(nodes)
    logs = []
    r._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    spy = {"analyze": 0, "records": []}
    _orig_analyze = r._analyze_interaction

    def _spy_analyze(record):
        spy["analyze"] += 1
        spy["records"].append(dict(record))
        return _orig_analyze(record)

    r._analyze_interaction = _spy_analyze
    return r, pool, nodes, logs, spy


def test_t06_reflection_skips_test_records_and_real_still_reflects():
    field = _SpyField()
    core = _SpyCore()
    r, pool, nodes, logs, spy = _mk_reflection(field, core)
    cid = "ctx:web:m49422t06:star"
    _mark(cid)
    _tpayload = {
        "correlation_id": cid, "user_input": "你是谁", "response": "我是AI。",
        "reasoning_path": "unknown", "user_name": "星轨",
    }
    # a) _reflect_on_latest 跳过测试记录并标记已处理
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": _tpayload})
    _qrec = [x for x in r._reflection_queue if x.get("correlation_id") == cid]
    assert len(_qrec) == 1 and _qrec[0].get("is_test") is True, _qrec
    assert r._reflect_on_latest() is None
    assert spy["analyze"] == 0 and _qrec[0].get("reflected") is True
    # b) _process_queue 跳过测试记录
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": dict(_tpayload)})
    _rq = r._process_queue()
    assert _rq.get("processed") == 0 and _rq.get("issues_found") == 0, _rq
    assert spy["analyze"] == 0 and pool.calls == [] and nodes.nodes == []
    # c) _do_reflect 跳过测试记录
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": dict(_tpayload)})
    r._do_reflect()
    assert spy["analyze"] == 0 and pool.calls == [] and nodes.nodes == []
    assert not [p for p in field.published
                if p.get("event_type") in (ReflectionEvent.INSIGHT, ReflectionEvent.ISSUE_FOUND)]
    assert r._reflection_count == 0
    _sk = [(lv, m) for lv, m in logs if "[A162][测试隔离]" in m and cid[:24] in m]
    assert len(_sk) >= 3 and all(lv == LogLevel.DEBUG for lv, _m in _sk), logs
    # is_test=True 无 mark 的同样跳过
    cid2 = "ctx:web:m49422t06b:unmarked"
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "correlation_id": cid2, "is_test": True, "user_input": "请确认本周值班安排",
        "response": "请于周四前确认。", "reasoning_path": "unknown", "user_name": "星轨",
    }})
    r._do_reflect()
    assert spy["analyze"] == 0 and pool.calls == [] and nodes.nodes == []
    # d) 真实轮仍复盘、写经验、写节点、发 INSIGHT
    _real = {
        "correlation_id": "ctx:real:m49422t06", "user_input": "你是谁",
        "response": "我是AI。", "reasoning_path": "unknown", "user_name": "星轨",
    }
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": _real})
    r._do_reflect()
    assert spy["analyze"] == 1, spy
    assert len(pool.calls) == 1, pool.calls
    assert len(nodes.nodes) == 1, nodes.nodes
    assert str(nodes.nodes[0].space_path).startswith("/反思/对话复盘"), nodes.nodes[0].space_path
    assert nodes.nodes[0].evol_level == "L2", nodes.nodes[0].evol_level
    _ins = [p for p in field.published if p.get("event_type") == ReflectionEvent.INSIGHT]
    assert len(_ins) == 1, field.published


# ==================================================================== T07 兴趣模型
def test_t07_interest_model_skips_test_entries_real_still_boosts():
    from organs.brain.PulseInterestModel import PulseInterestModel
    m = PulseInterestModel("兴趣模型")
    field = _SpyField()
    core = _SpyCore()
    m.set_info_field(field)
    m.set_pulse_core(core)
    m.start()
    logs = []
    m._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    calls = {"boost": 0, "insight": 0}
    _ob = m._analyze_and_boost
    _oi = m._on_reflection_insight

    def _sb(text):
        calls["boost"] += 1
        return _ob(text)

    def _si(payload):
        calls["insight"] += 1
        return _oi(payload)

    m._analyze_and_boost = _sb
    m._on_reflection_insight = _si
    cid = "ctx:web:m49422t07:star"
    _mark(cid)
    before = dict(m._interests)
    # 四个入口测试 payload（混合 mark cid / is_test=True）
    m.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "技术架构设计模式就是模块边界划分", "correlation_id": cid}})
    m.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "response": "技术架构设计模式", "correlation_id": cid, "is_test": True}})
    m.on_pulse({"event_type": EarEvent.HEARD, "payload": {
        "text": "技术架构设计模式", "correlation_id": cid}})
    m.on_pulse({"event_type": ReflectionEvent.INSIGHT, "payload": {
        "domain": "技术", "issue_types": ["identity_erosion"],
        "correlation_id": cid}})
    m.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "技术架构设计模式", "correlation_id": "ctx:web:m49422t07b",
        "is_test": True}})
    assert calls["boost"] == 0 and calls["insight"] == 0, calls
    assert m._interests == before, (before, m._interests)
    assert not [p for p in field.published if p.get("event_type") == InterestEvent.CHANGED]
    assert len([m_ for _lv, m_ in logs if "[A162][测试隔离] 兴趣模型跳过测试轮" in m_]) >= 5, logs
    # 真实 payload 正常增强并发 CHANGED
    m.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": "技术架构设计模式就是模块边界划分", "correlation_id": "ctx:real:m49422t07"}})
    assert calls["boost"] == 1, calls
    assert m._interests["技术架构"] > before["技术架构"]
    assert any(p.get("event_type") == InterestEvent.CHANGED for p in field.published)
    # 真实 INSIGHT 正常增强
    _b2 = dict(m._interests)
    m.on_pulse({"event_type": ReflectionEvent.INSIGHT, "payload": {
        "domain": "身份", "issue_types": ["identity_erosion"],
        "correlation_id": "ctx:real:m49422t07b"}})
    assert calls["insight"] == 1, calls
    assert m._interests["人文哲学"] > _b2["人文哲学"]


# ==================================================================== T08 端到端事件链
class _SyncSpyField:
    """无 submit_adaptive_task → SPEAK 入队后同步 _do_reflect；publish 作为订阅侧 spy。"""

    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)


def test_t08_end_to_end_speak_to_reflection_no_insight_for_test_and_real_chain_ok():
    field = _SyncSpyField()
    core = _SpyCore()
    from organs.brain.PulseReflection import PulseReflection
    r = PulseReflection("前额叶")
    r.start()
    r.set_info_field(field)
    r.set_pulse_core(core)
    pool = _ExpPool()
    nodes = _NodePool()
    r.set_experience_pool(pool)
    r.set_node_pool(nodes)
    logs = []
    r._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    cid = "ctx:web:m49422t08:star"
    _mark(cid)
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "correlation_id": cid, "is_test": True, "user_input": "请确认本周值班安排",
        "response": "请于周四前确认。", "reasoning_path": "rule_match", "user_name": "星轨",
    }})
    assert pool.calls == [] and nodes.nodes == [], (pool.calls, nodes.nodes)
    assert not [p for p in field.published
                if p.get("event_type") in (ReflectionEvent.INSIGHT, ReflectionEvent.ISSUE_FOUND)]
    assert any("[A162][测试隔离] 前额叶跳过测试轮复盘" in m for _lv, m in logs), logs
    # 真实轮链仍通：SPEAK → 同步复盘 → 经验/节点/INSIGHT 订阅侧收到
    r.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "correlation_id": "ctx:real:m49422t08", "user_input": "你是谁",
        "response": "我是AI。", "reasoning_path": "unknown", "user_name": "星轨",
    }})
    assert len(pool.calls) == 1 and len(nodes.nodes) == 1, (pool.calls, nodes.nodes)
    _ins = [p for p in field.published if p.get("event_type") == ReflectionEvent.INSIGHT]
    assert len(_ins) == 1, field.published


# ==================================================================== T09/T10 审计分支（M271 缺口）
def _mk_iw_gap_counter():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.organ_name = "内在世界"
    logs = []
    emits = []
    gap_calls = []
    iw._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    iw._emit = lambda et, payload=None, **kw: emits.append((et, dict(payload or {})))
    iw._enhance_answer = lambda **k: k.get("answer", "")
    iw._build_memory_context = lambda *a, **k: {}
    iw._m269_record_gap = lambda q, reason: (gap_calls.append((q, reason)) or "gap-node")
    return iw, logs, emits, gap_calls


def _m271_ctx(cid, is_test=None, question="火星土壤成分是什么"):
    payload = {"correlation_id": cid}
    if is_test is not None:
        payload["is_test"] = is_test
    return SimpleNamespace(
        question=question, correlation_id=cid, user_name="星轨", payload=payload,
        _question_complexity=0.3, empathetic_note="", _memory_context={},
        _strategy_context={})


def test_t09_inner_world_m271_local_first_gap_skipped_for_test_real_still_records():
    iw, logs, _emits, gap_calls = _mk_iw_gap_counter()
    iw._m271_build_local_understanding = lambda ctx, guidance=None: {"understanding": ""}
    iw._m271_build_field_correction_request = lambda und: {
        "fields_for_correction": [], "whole_question_delegate": False, "target": "stub"}
    iw._m271_consume_field_correction = lambda *a, **k: {"applied": False}
    cid = "ctx:web:m49422t09:star"
    _mark(cid)
    out = iw._m271_local_first_fallback(_m271_ctx(cid), guidance={})
    assert out.get("status") == "m271_local_evidence_gap", out
    assert gap_calls == [], gap_calls
    assert "本地没有找到足够证据" in str(out.get("answer")), out
    _sk = [(lv, m) for lv, m in logs if "[A162][测试隔离]" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), logs
    # is_test=True 无 mark
    out_bt = iw._m271_local_first_fallback(
        _m271_ctx("ctx:web:m49422t09b", is_test=True), guidance={}, is_background=True)
    assert out_bt.get("status") == "m271_local_background_skipped", out_bt
    assert gap_calls == [], gap_calls
    # 真实轮仍记缺口
    out_r = iw._m271_local_first_fallback(_m271_ctx("ctx:real:m49422t09"), guidance={})
    assert out_r.get("status") == "m271_local_evidence_gap", out_r
    assert gap_calls == [("火星土壤成分是什么", "m271_local_evidence_gap")], gap_calls
    iw._m271_local_first_fallback(
        _m271_ctx("ctx:real:m49422t09b"), guidance={}, is_background=True)
    assert gap_calls[-1][1] == "m271_local_background_skipped", gap_calls


def test_t10_inner_world_m271_legacy_brief_short_gap_skipped_for_test(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_M271_LOCAL_FIRST", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M271_DELEGATE_BRIEF", True, raising=False)
    iw, logs, _emits, gap_calls = _mk_iw_gap_counter()
    iw._m271_build_delegate_brief = lambda ctx: ""
    iw._m271_brief_quality = lambda brief: False
    cid = "ctx:web:m49422t10:star"
    _mark(cid)
    # 问句命中内部元认知过滤，避免走 ReasoningExperience 落盘（只测 brief 不足分支）
    q = "这个结论的前提是什么"
    out = iw._fallback_to_lung_model(_m271_ctx(cid, question=q), guidance={})
    assert out.get("status") == "m271_brief_short", out
    assert gap_calls == [], gap_calls
    assert out.get("answer") == "这个我暂时想不清楚，我先记下来。", out
    _sk = [(lv, m) for lv, m in logs if "[A162][测试隔离]" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), logs
    # 真实轮同路径仍记缺口（m269_record_gap 桩返回 gap-node）
    out_r = iw._fallback_to_lung_model(_m271_ctx("ctx:real:m49422t10", question=q), guidance={})
    assert out_r.get("status") == "m271_brief_short", out_r
    assert gap_calls == [(q, "delegate_brief_too_short")], gap_calls
