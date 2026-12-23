# -*- coding: utf-8 -*-
"""★493.424 A163 测试轮学习旁路源头隔离（T01~T10）。

全部真实调用目标方法/真实事件入口；经验池/验证库/语义课程/trace 全用 tmp 或 fake，
不写生产 data/logs；统一用 is_test 或测试 cid 判定，不依赖文本关键词/user_name。
"""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
from collections import deque
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus import dialogue_process_trace as tr
from nucleus._silent_except import silent_exc
from nucleus.const import (
    ChatEvent,
    Event,
    HeartEvent,
    HormonesEvent,
    LogLevel,
    MouthEvent,
    QICAEvent,
)


def _reset_test_cids():
    try:
        with tr._M420_TEST_CIDS_LOCK:
            tr._M420_TEST_CIDS.clear()
    except Exception as _e:
        silent_exc(_e, where="test_m49424::reset_test_cids", level="debug")


@pytest.fixture(autouse=True)
def _clean_test_cids(monkeypatch, tmp_path):
    _reset_test_cids()
    monkeypatch.setenv("M426_TRACE_ROOT", str(tmp_path))
    yield
    _reset_test_cids()


def _mark(cid, role="star"):
    tr.mark_test_cid(cid, role)


def _set_sem_flags(monkeypatch, async_on=False):
    monkeypatch.setattr(config, "ENABLE_M49416_SEMANTIC_SHADOW_ASYNC", async_on, raising=False)
    monkeypatch.setattr(config, "M49416_SHADOW_DEADLINE_S", 8.0, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49416_GATE_WINDOW_OBSERVE", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49416_GATE_WINDOW_ENFORCE", False, raising=False)
    monkeypatch.setattr(config, "M49416_W1_EXEMPT_INTENTS",
                        ("时间日程", "状态查询", "健康检查", "身份确认"), raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_LLM_OVERRIDE_PROPOSAL_CONSUME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_PROPOSAL_CONSUME", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49401_REQUEST_ARBITRATOR", False, raising=False)
    monkeypatch.setattr(config, "M49401_PROPOSAL_CONSUME_PCT", 0, raising=False)
    from organs.brain import PulseSemanticComprehension as PSM
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    if hasattr(PSM, "_M416_TPL_WIN"):
        PSM._M416_TPL_WIN.clear()
    PSM._M416_W1_HITS = 0


def _tmp_hub(tmp_path):
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    return VerificationLearningHub(
        file_path=str(tmp_path / "verification_learning.json"),
        strategies_path=str(tmp_path / "lesson_strategies.json"))


class _QicaSpy:
    def __init__(self):
        self.calls = []

    def classify_internal(self, payload):
        self.calls.append(dict(payload))
        return {
            "task_type": "一般对话", "channel": "fast", "wake_organs": ["mouth"],
            "need_reasoner": False, "matched_rule_id": "",
            "intent_type": "一般对话",
            "suggested_method": "knowledge_retrieve", "knowledge_paths": ["/知识"],
        }


def _mk_sem(tmp_path, monkeypatch, *, llm=None, vl_hub=None, local_conf=0.2,
            qica=None, real_local=False, real_confidence=False):
    from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as PSC
    from nucleus.qica.IntentChannels import ALL_INTENTS
    s = PSC.__new__(PSC)
    s.organ_name = "语义理解器"
    s.qica = qica
    s.lung = SimpleNamespace(model_name="fake-model")
    s.node_pool = None
    s._lessons = {}
    s._lessons_file = str(tmp_path / "semantic_lessons.json")
    s._intent_enum = None
    s._lessons_lock = threading.Lock()
    s._classify_claim_lock = threading.Lock()
    s._classify_claimed = {}
    s._classify_dup_ignored = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
    s._api_call_limit_per_hour = 30
    s._lesson_feedback_interval = 5
    s._vl_hub = vl_hub
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._api_call_window_start = 0.0
    s._api_call_count = 0
    s._llm_call_count = 0
    s._lesson_count = 0
    s._lesson_feedback_counter = 0
    s._api_lock = threading.Lock()
    s.emits = []
    s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append((lvl, str(msg)))
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    if real_confidence:
        s._calculate_confidence = lambda *a, **k: 0.9
    else:
        s._calculate_confidence = lambda *a, **k: local_conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    if not real_local:
        s._local_classify = lambda *a, **k: {
            "intent_type": "一般对话", "suggested_method": "knowledge_retrieve",
            "knowledge_paths": ["/知识"], "channel": "fast",
            "wake_organs": ["mouth"], "need_reasoner": False,
            "matched_rule_id": "",
        }
    _set_sem_flags(monkeypatch)
    return s


def _wait_shadow(s, cid, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = s._m416_shadow_state(cid)
        if st.get("state") in ("done", "timeout", "error", "rejected"):
            return st
        time.sleep(0.02)
    return s._m416_shadow_state(cid)


# ==================================================================== T01 语义课程/验证隔离
def test_t01_semantic_test_turn_skips_lesson_and_growth_comparison(tmp_path, monkeypatch):
    hub = _tmp_hub(tmp_path)
    llm = {"intent": "知识查询", "confidence": 0.9,
           "method": "knowledge_retrieve", "paths": ["/知识"]}
    s = _mk_sem(tmp_path, monkeypatch, llm=llm, vl_hub=hub, local_conf=0.2)
    calls = {"lesson": 0, "growth": 0}
    _orig_lesson = s._record_lesson
    _orig_growth = s._record_growth_comparison

    def _spy_lesson(*a, **k):
        calls["lesson"] += 1
        return _orig_lesson(*a, **k)

    def _spy_growth(*a, **k):
        calls["growth"] += 1
        return _orig_growth(*a, **k)

    s._record_lesson = _spy_lesson
    s._record_growth_comparison = _spy_growth

    cid = "ctx:web:m49424t01:star"
    _mark(cid)
    r = s._on_semantic_classify({
        "content": "请确认明天上午的值班人员", "user_name": "星轨",
        "correlation_id": cid, "session_id": "star_t01", "is_test": True})
    assert r.get("status") == "classified", r
    assert calls == {"lesson": 0, "growth": 0}, calls
    assert not (tmp_path / "semantic_lessons.json").exists()
    assert not (tmp_path / "verification_learning.json").exists()
    _sk = [(lv, m) for lv, m in s.logs
           if "[A163][测试隔离] 语义理解跳过测试轮学习写入" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), s.logs
    assert any(str(et) == str(QICAEvent.CLASSIFY_RESULT) for et, _, _ in s.emits), s.emits

    # 真实轮仍写课程与验证记录（tmp）
    real_cid = "ctx:real:m49424t01"
    r2 = s._on_semantic_classify({
        "content": "请说明检索延迟偏高的原因", "user_name": "星轨",
        "correlation_id": real_cid, "session_id": "real_t01"})
    assert r2.get("status") == "classified", r2
    assert calls["lesson"] == 1 and calls["growth"] == 1, calls
    assert (tmp_path / "semantic_lessons.json").exists()
    assert (tmp_path / "verification_learning.json").exists()
    lessons = json.loads((tmp_path / "semantic_lessons.json").read_text(encoding="utf-8"))
    assert any("检索延迟" in str(v.get("content", "")) for v in lessons.values()), lessons
    vdata = json.loads((tmp_path / "verification_learning.json").read_text(encoding="utf-8"))
    ents = vdata.get("entries") or []
    assert any(e.get("organ") == "semantic" and e.get("task_type") == "classify"
               for e in ents), ents


# ==================================================================== T02 影子异步/成长对比
def test_t02_semantic_shadow_async_test_no_write_and_real_callback_writes(tmp_path, monkeypatch):
    hub = _tmp_hub(tmp_path)
    llm = {"intent": "知识查询", "confidence": 0.9,
           "method": "knowledge_retrieve", "paths": ["/知识"]}
    s = _mk_sem(tmp_path, monkeypatch, llm=llm, vl_hub=hub, local_conf=0.2)
    _set_sem_flags(monkeypatch, async_on=True)
    calls = {"lesson": 0, "growth": 0}
    _orig_lesson = s._record_lesson
    _orig_growth = s._record_growth_comparison

    def _spy_lesson(*a, **k):
        calls["lesson"] += 1
        return _orig_lesson(*a, **k)

    def _spy_growth(*a, **k):
        calls["growth"] += 1
        return _orig_growth(*a, **k)

    s._record_lesson = _spy_lesson
    s._record_growth_comparison = _spy_growth
    try:
        cid = "ctx:web:m49424t02:star"
        _mark(cid)
        r = s._on_semantic_classify({
            "content": "请确认明天上午的值班人员", "user_name": "星轨",
            "correlation_id": cid, "session_id": "star_t02", "is_test": True})
        assert r.get("status") == "classified", r
        st = _wait_shadow(s, cid)
        assert st.get("state") in ("done", "rejected"), st
        assert calls["lesson"] == 0 and calls["growth"] == 0, calls
        assert not (tmp_path / "semantic_lessons.json").exists()
        assert not (tmp_path / "verification_learning.json").exists()
        _sk = [m for _lv, m in s.logs
               if "[A163][测试隔离] 语义理解跳过测试轮学习写入" in m and cid[:24] in m]
        assert len(_sk) >= 1, s.logs

        # 真实轮影子回调仍执行学习写入（tmp）
        real_cid = "ctx:real:m49424t02"
        r2 = s._on_semantic_classify({
            "content": "请说明检索延迟偏高的原因", "user_name": "星轨",
            "correlation_id": real_cid, "session_id": "real_t02"})
        assert r2.get("status") == "classified", r2
        st2 = _wait_shadow(s, real_cid)
        assert st2.get("state") in ("done", "rejected"), st2
        assert calls["lesson"] == 1, calls
        assert (tmp_path / "semantic_lessons.json").exists()
        lessons = json.loads((tmp_path / "semantic_lessons.json").read_text(encoding="utf-8"))
        assert any("检索延迟" in str(v.get("content", "")) for v in lessons.values()), lessons

        # 同步真实轮仍走成长对比（验证库 tmp 写入）
        _set_sem_flags(monkeypatch, async_on=False)
        s_sync = _mk_sem(tmp_path, monkeypatch, llm=llm, vl_hub=hub, local_conf=0.2)
        rs = s_sync._on_semantic_classify({
            "content": "请说明检索延迟偏高的原因", "user_name": "星轨",
            "correlation_id": "ctx:real:m49424t02sync", "session_id": "real_t02sync"})
        assert rs.get("status") == "classified", rs
        vdata = json.loads((tmp_path / "verification_learning.json").read_text(encoding="utf-8"))
        assert any(e.get("organ") == "semantic" for e in (vdata.get("entries") or [])), vdata
    finally:
        s._m416_shutdown()


# ==================================================================== T03 内在世界 symbolic 验证记录
def _mk_iw_logs():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.organ_name = "内在世界"
    iw.logs = []
    iw._log = lambda lv, msg, *a, **k: iw.logs.append((lv, str(msg)))
    return iw


def test_t03_symbolic_reason_test_turn_skips_verification_record(tmp_path, monkeypatch):
    import nucleus.mnemosyne.verification_learning_hub as vhmod
    hub = _tmp_hub(tmp_path)
    monkeypatch.setattr(vhmod, "get_verification_learning_hub", lambda: hub)
    iw = _mk_iw_logs()
    cid = "ctx:web:m49424t03:star"
    _mark(cid)
    ctx_t = SimpleNamespace(question="请确认明天上午的值班人员",
                            correlation_id=cid, user_name="星轨",
                            payload={"correlation_id": cid, "is_test": True})
    assert iw._detect_symbolic_reason(ctx_t) is None
    assert not (tmp_path / "verification_learning.json").exists()
    _sk = [(lv, m) for lv, m in iw.logs
           if "[A163][测试隔离] 内在世界跳过测试轮验证记录" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), iw.logs

    real_cid = "ctx:real:m49424t03"
    ctx_r = SimpleNamespace(question="请确认明天上午的值班人员",
                            correlation_id=real_cid, user_name="星轨",
                            payload={"correlation_id": real_cid})
    assert iw._detect_symbolic_reason(ctx_r) is None
    assert (tmp_path / "verification_learning.json").exists()
    data = json.loads((tmp_path / "verification_learning.json").read_text(encoding="utf-8"))
    ents = data.get("entries") or []
    assert any(e.get("organ") == "inner_world"
               and e.get("task_type") == "symbolic_unknown" for e in ents), ents


# ==================================================================== T04 全局学习综合优化隔离
def test_t04_global_learner_test_marker_and_test_lessons_do_not_write_pool(tmp_path, monkeypatch):
    from organs.core.PulseGlobalLearner import PulseGlobalLearner
    from nucleus.mnemosyne.experience_pool import ExperiencePool
    monkeypatch.setattr(config, "ENABLE_GLOBAL_LEARNER", True, raising=False)
    learner = PulseGlobalLearner("全局学习器")
    logs = []
    learner._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    pool = ExperiencePool(base_dir=str(tmp_path / "exp"))
    learner.set_experience_pool(pool)

    cid = "ctx:web:m49424t04:star"
    _mark(cid)
    test_lesson = {
        "content": "请确认明天上午的值班人员",
        "local": {"intent": "时间日程", "method": "rule_reason",
                  "paths": ["/知识"], "confidence": 0.56},
        "llm": {"intent": "任务执行", "method": "rule_reason",
                "paths": ["/知识"], "confidence": 0.92},
        "reason": "low_confidence", "timestamp": time.time(),
        "correlation_id": cid, "is_test": True,
    }
    real_lesson = {
        "content": "对话样本积累显示答复语气需要更稳定",
        "local": {"intent": "一般对话", "method": "knowledge_retrieve",
                  "paths": ["/知识"], "confidence": 0.3},
        "llm": {"intent": "一般对话", "method": "knowledge_retrieve",
                "paths": ["/知识"], "confidence": 0.5},
        "reason": "low_confidence", "timestamp": time.time(),
        "correlation_id": "ctx:real:m49424t04", "is_test": False,
    }
    learner.set_lessons_provider(lambda limit=10: [test_lesson, real_lesson])

    # 1) 采集语义课程时过滤测试来源课程
    samples = learner._collect_semantic_samples(10)
    assert len(samples) == 1 and samples[0]["content"] == real_lesson["content"], samples
    assert any("[A163][测试隔离]" in m and "过滤测试来源课程" in m
               for _lv, m in logs), logs

    # 2) 测试标记样本输入：综合优化 0 条、经验池不写
    test_sample = {"source": "semantic", "content": "请确认明天上午的值班人员",
                   "category": "综合优化", "local_confidence": 0.5,
                   "correlation_id": cid, "is_test": True}
    assert learner._execute_comparisons([test_sample]) == 0
    assert len(pool._experiences) == 0, pool._experiences
    # 3) 测试上下文入口（is_test / 仅测试 cid）跳过审计合成
    assert learner._run_audit_cycle({"is_test": True, "correlation_id": cid}).get("status") == "ignored_test"
    assert learner._run_audit_cycle({"correlation_id": cid}).get("status") == "ignored_test"
    assert learner.on_pulse({"event_type": HeartEvent.BEAT,
                             "payload": {"is_test": True, "correlation_id": cid}}).get("status") == "ignored_test"
    assert len(pool._experiences) == 0, pool._experiences
    assert any("全局学习跳过测试轮综合优化" in m for _lv, m in logs), logs
    # 3b) 整轮审计（无测试 payload，但课程源只有测试课程）：过滤后不写任何经验
    learner.set_lessons_provider(lambda limit=10: [test_lesson])
    cyc = learner._run_audit_cycle()
    assert cyc.get("samples_taken") == 0 and cyc.get("lessons_learned") == 0, cyc
    assert len(pool._experiences) == 0, pool._experiences
    learner.set_lessons_provider(lambda limit=10: [test_lesson, real_lesson])

    # 4) 真实课程仍按原逻辑合成 1 条综合优化经验
    samples2 = learner._collect_semantic_samples(10)
    assert len(samples2) == 1, samples2
    assert learner._execute_comparisons(samples2) == 1
    assert len(pool._experiences) == 1, pool._experiences
    assert "综合优化" in str(pool._experiences[0].get("summary", "")
                              or pool._experiences[0].get("content", "")
                              or json.dumps(pool._experiences[0], ensure_ascii=False))
    assert len(learner.get_recent_conclusions(5)) == 1


# ==================================================================== T05 QICA 会话历史隔离
def test_t05_qica_test_turn_no_session_history_and_real_turn_buckets(tmp_path, monkeypatch):
    from nucleus.qica.QICA import QICA
    monkeypatch.setattr(config, "ENABLE_QICA_MULTI_CHANNEL", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_QICA_FUSION_ROUTING", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49311_SESSION_ISOLATION", True, raising=False)
    q = QICA("QICA")
    logs = []
    q._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    q.emitted = []
    q._emit = lambda et, payload=None, **k: q.emitted.append((et, dict(payload or {})))

    cid = "ctx:web:m49424t05:star"
    _mark(cid)
    test_sess = "star_live_m49424_s1"
    tq = "请确认明天上午的值班人员"
    r = q.on_pulse({"event_type": QICAEvent.CLASSIFY, "payload": {
        "content": tq, "user_name": "星轨", "correlation_id": cid,
        "session_id": test_sess, "is_test": True}})
    assert isinstance(r, dict) and r.get("intent_type"), r
    assert test_sess not in getattr(q, "_session_histories", {}), list(q._session_histories)
    snap = q.get_state_snapshot()
    _sess = snap.get("session_histories") or {}
    assert test_sess not in _sess, _sess
    _snap_txt = json.dumps(snap, ensure_ascii=False)
    assert tq not in _snap_txt and cid not in _snap_txt
    _sk = [(lv, m) for lv, m in logs
           if "[A163][测试隔离] QICA 跳过测试轮会话记录" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), logs

    real_sess = "real_live_m49424_s2"
    rq = "请说明检索延迟偏高的原因"
    r2 = q.on_pulse({"event_type": QICAEvent.CLASSIFY, "payload": {
        "content": rq, "user_name": "星轨", "correlation_id": "ctx:real:m49424t05",
        "session_id": real_sess}})
    assert isinstance(r2, dict) and r2.get("intent_type"), r2
    assert real_sess in q._session_histories, list(q._session_histories)
    hist = list(q._session_histories[real_sess][0])
    assert len(hist) == 1 and hist[0].get("raw_text") == rq, hist
    snap2 = q.get_state_snapshot()
    assert real_sess in (snap2.get("session_histories") or {})
    assert test_sess not in (snap2.get("session_histories") or {})


# ==================================================================== T06 激素情绪状态隔离
def _mk_hormones():
    from organs.endocrine.PulseHormones import PulseHormones
    h = PulseHormones("激素")
    logs = []
    emits = []
    h._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    h._emit = lambda et, payload=None, **k: emits.append((et, dict(payload or {})))
    h._write_emotion_log = lambda *a, **k: None
    h.logs = logs
    h.emits = emits
    return h


def test_t06_hormones_test_event_zero_state_change_and_real_updates(tmp_path):
    h = _mk_hormones()
    cid = "ctx:web:m49424t06:star"
    _mark(cid)
    tq = "请确认明天上午的值班人员"
    before_tl = copy.deepcopy(h._emotion_timeline)
    before_hist = copy.deepcopy(h._emotion_history)
    before_social = copy.deepcopy(h._social_memory)
    before_cur = (h._current_emotion, h._emotion_intensity)
    r = h.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": tq, "user_name": "星轨", "correlation_id": cid, "is_test": True}})
    assert r == {"status": "ignored_test"}, r
    assert h._emotion_timeline == before_tl == []
    assert h._emotion_history == before_hist == []
    assert h._social_memory == before_social == {}
    assert (h._current_emotion, h._emotion_intensity) == before_cur
    assert not h.emits and not getattr(h, "_detect_count", 0)
    _sk = [(lv, m) for lv, m in h.logs
           if "[A163][测试隔离] 激素跳过测试轮状态写入" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), h.logs

    # 真实轮仍正常追加时间线/历史并更新社会记忆键
    r2 = h.on_pulse({"event_type": HormonesEvent.DETECT, "payload": {
        "content": "今天温度适宜，风很轻", "user_name": "星轨",
        "correlation_id": "ctx:real:m49424t06"}})
    assert isinstance(r2, dict) and r2.get("status") != "ignored_test", r2
    assert len(h._emotion_timeline) == 1 and len(h._emotion_history) == 1
    assert h._emotion_timeline[0].get("content") == "今天温度适宜，风很轻"
    snap_meta = {"extra_state": {"emotion_timeline": h.emotion_timeline}}
    _txt = json.dumps(snap_meta, ensure_ascii=False)
    assert tq not in _txt and "请确认明天上午的值班人员" not in _txt
    assert "今天温度适宜" in _txt


# ==================================================================== T07 推理 trace 隔离
def _mk_iw_trace():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.organ_name = "内在世界"
    iw._inference_trace = []
    iw._max_trace = 100
    iw.logs = []
    iw._log = lambda lv, msg, *a, **k: iw.logs.append((lv, str(msg)))
    iw._attribute_meaning = lambda *a, **k: None
    iw._cache_inference = lambda *a, **k: None
    iw._record_conversation = lambda *a, **k: None
    return iw


def test_t07_trace_inference_test_turn_not_appended_and_real_appends(tmp_path, monkeypatch):
    from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
    iw = _mk_iw_trace()
    cs = ContextSnapshot(base_dir=str(tmp_path / "ctx"))
    cid = "ctx:web:m49424t07:star"
    _mark(cid)
    tq = "请确认明天上午的值班人员"
    iw._trace_inference(tq, "请于周四前确认。", "rule", 0.9, "星轨", correlation_id=cid)
    assert iw._inference_trace == []
    assert not (tmp_path / "ctx" / "inference_trace.json").exists()
    _sk = [(lv, m) for lv, m in iw.logs
           if "[A163][测试隔离] 内在世界跳过测试轮推理链记录" in m and cid[:24] in m]
    assert _sk and all(lv == LogLevel.DEBUG for lv, _m in _sk), iw.logs
    assert cs.save_inference_trace(iw.get_inference_trace()) is True
    assert not (tmp_path / "ctx" / "inference_trace.json").exists()

    real_cid = "ctx:real:m49424t07"
    rq = "请说明检索延迟偏高的原因"
    iw._trace_inference(rq, "检索延迟偏高通常与索引或召回路径有关。", "rule", 0.9,
                        "星轨", correlation_id=real_cid)
    assert len(iw._inference_trace) == 1
    assert iw._inference_trace[0].get("question") == rq
    assert cs.save_inference_trace(iw.get_inference_trace()) is True
    p = tmp_path / "ctx" / "inference_trace.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data.get("total_count") == 1, data
    _txt = json.dumps(data, ensure_ascii=False)
    assert rq in _txt and tq not in _txt


# ==================================================================== T08 两种测试入口各测一遍
def test_t08_is_test_only_and_marked_cid_only_both_skip_neutral_question(tmp_path, monkeypatch):
    from nucleus.qica.QICA import QICA
    monkeypatch.setattr(config, "ENABLE_QICA_MULTI_CHANNEL", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_QICA_FUSION_ROUTING", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49311_SESSION_ISOLATION", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_GLOBAL_LEARNER", True, raising=False)
    q_question = "请确认明天上午的值班人员"
    llm = {"intent": "知识查询", "confidence": 0.9,
           "method": "knowledge_retrieve", "paths": ["/知识"]}

    for _idx, _mode in enumerate(("is_test_only", "marked_cid_only")):
        _tag = f"{_mode}_{_idx}"
        _cid = f"ctx:web:m49424t08{_idx}:star"
        if _mode == "marked_cid_only":
            _mark(_cid)
        _pl_extra = {"is_test": True} if _mode == "is_test_only" else {}

        # 1) 语义理解
        _tdir = tmp_path / f"sem_{_tag}"
        _tdir.mkdir(parents=True, exist_ok=True)
        hub = _tmp_hub(_tdir)
        s = _mk_sem(_tdir, monkeypatch, llm=llm, vl_hub=hub, local_conf=0.2)
        calls = {"lesson": 0}
        _orig_lesson_t08 = s._record_lesson

        def _spy_lesson(*a, **k):
            calls["lesson"] += 1
            return _orig_lesson_t08(*a, **k)

        s._record_lesson = _spy_lesson
        _r = s._on_semantic_classify({
            "content": q_question, "user_name": "星轨", "correlation_id": _cid,
            "session_id": f"s_{_tag}", **_pl_extra})
        assert _r.get("status") == "classified", _r
        assert calls["lesson"] == 0, calls
        assert not (_tdir / "semantic_lessons.json").exists()
        assert not (_tdir / "verification_learning.json").exists()
        assert any("[A163][测试隔离] 语义理解跳过测试轮学习写入" in m
                   and _cid[:24] in m for _lv, m in s.logs), s.logs

        # 2) 内在世界 symbolic
        import nucleus.mnemosyne.verification_learning_hub as vhmod
        _hdir = tmp_path / f"hub_{_tag}"
        _hdir.mkdir(parents=True, exist_ok=True)
        _hub = _tmp_hub(_hdir)
        monkeypatch.setattr(vhmod, "get_verification_learning_hub", lambda _h=_hub: _h)
        iw = _mk_iw_logs()
        _ctx = SimpleNamespace(question=q_question, correlation_id=_cid, user_name="星轨",
                               payload={"correlation_id": _cid, **_pl_extra})
        assert iw._detect_symbolic_reason(_ctx) is None
        assert not (_hdir / "verification_learning.json").exists()
        assert any("[A163][测试隔离] 内在世界跳过测试轮验证记录" in m
                   and _cid[:24] in m for _lv, m in iw.logs), iw.logs

        # 3) QICA
        q = QICA("QICA")
        _qlogs = []
        q._log = lambda lv, msg, *a, **k: _qlogs.append((lv, str(msg)))
        q._emit = lambda et, payload=None, **k: None
        _sess = f"star_{_tag}_sess"
        qr = q.on_pulse({"event_type": QICAEvent.CLASSIFY, "payload": {
            "content": q_question, "user_name": "星轨", "correlation_id": _cid,
            "session_id": _sess, **_pl_extra}})
        assert isinstance(qr, dict) and qr.get("intent_type"), qr
        assert _sess not in q._session_histories
        assert q_question not in json.dumps(q.get_state_snapshot(), ensure_ascii=False)
        assert any("[A163][测试隔离] QICA 跳过测试轮会话记录" in m
                   and _cid[:24] in m for _lv, m in _qlogs), _qlogs

        # 4) 激素
        h = _mk_hormones()
        hr = h.on_pulse({"event_type": HormonesEvent.DETECT, "payload": {
            "content": q_question, "user_name": "星轨", "correlation_id": _cid,
            **_pl_extra}})
        assert hr == {"status": "ignored_test"}, hr
        assert h._emotion_timeline == [] and h._emotion_history == [] and h._social_memory == {}
        assert any("[A163][测试隔离] 激素跳过测试轮状态写入" in m
                   and _cid[:24] in m for _lv, m in h.logs), h.logs

        # 5) 推理 trace
        itw = _mk_iw_trace()
        _is_test_kw = (_mode == "is_test_only")
        itw._trace_inference(q_question, "请于周四前确认。", "rule", 0.9, "星轨",
                             correlation_id=_cid, is_test=_is_test_kw)
        assert itw._inference_trace == []
        assert any("[A163][测试隔离] 内在世界跳过测试轮推理链记录" in m
                   and _cid[:24] in m for _lv, m in itw.logs), itw.logs


# ==================================================================== T09 真实轮端到端
def test_t09_real_turn_end_to_end_still_writes_tmp_learning_state(tmp_path, monkeypatch):
    from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
    from nucleus.mnemosyne.experience_pool import ExperiencePool
    from organs.core.PulseGlobalLearner import PulseGlobalLearner
    monkeypatch.setattr(config, "ENABLE_GLOBAL_LEARNER", True, raising=False)
    llm = {"intent": "知识查询", "confidence": 0.9,
           "method": "knowledge_retrieve", "paths": ["/知识"]}
    hub = _tmp_hub(tmp_path)
    s = _mk_sem(tmp_path, monkeypatch, llm=llm, vl_hub=hub, local_conf=0.2)
    cid = "ctx:real:m49424t09"
    q = "请说明检索延迟偏高的原因"
    r = s._on_semantic_classify({"content": q, "user_name": "星轨",
                                 "correlation_id": cid, "session_id": "real_t09"})
    assert r.get("status") == "classified", r
    assert (tmp_path / "semantic_lessons.json").exists()
    assert (tmp_path / "verification_learning.json").exists()
    assert any(str(et) == str(QICAEvent.CLASSIFY_RESULT) for et, _, _ in s.emits), s.emits

    iw = _mk_iw_trace()
    iw._trace_inference(q, "检索延迟偏高通常与索引或召回路径有关。", "rule", 0.9,
                        "星轨", correlation_id=cid)
    cs = ContextSnapshot(base_dir=str(tmp_path / "ctx"))
    assert cs.save_inference_trace(iw.get_inference_trace()) is True
    trace_doc = json.loads((tmp_path / "ctx" / "inference_trace.json").read_text(encoding="utf-8"))
    assert trace_doc.get("total_count") == 1 and q in json.dumps(trace_doc, ensure_ascii=False)

    # 真实课程进入 GlobalLearner（读取上面 tmp 落盘的 semantic_lessons）
    lessons = json.loads((tmp_path / "semantic_lessons.json").read_text(encoding="utf-8"))
    _lesson_rows = list(lessons.values())
    learner = PulseGlobalLearner("全局学习器")
    learner._log = lambda *a, **k: None
    pool = ExperiencePool(base_dir=str(tmp_path / "exp"))
    learner.set_experience_pool(pool)
    learner.set_lessons_provider(lambda limit=10: _lesson_rows)
    samples = learner._collect_semantic_samples(10)
    assert len(samples) == 1 and samples[0]["content"] == q, samples
    assert learner._execute_comparisons(samples) == 1
    assert len(pool._experiences) == 1, pool._experiences


# ==================================================================== T10 元数据链路探针
class _SpyField:
    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)


class _SpyCore:
    def emit(self, source_organ, event_type, payload, priority=5, layer="L1", **kw):
        return {"pulse_id": "p", "source_organ": source_organ,
                "event_type": event_type, "payload": payload,
                "priority": priority, "layer": layer}


def _mk_cortex():
    from organs.brain.PulseCortex import PulseCortex
    c = PulseCortex.__new__(PulseCortex)
    c._log = lambda *a, **k: None
    c._log_ignored_exception = lambda *a, **k: None
    c.qica = object()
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
    c._m49401_last_turn = {}
    c._m49401_last_turns = []
    c.emitted = []

    def _cap_emit(event_type, payload=None, **kw):
        p = dict(payload or {}) if isinstance(payload, dict) else {}
        c.emitted.append((event_type, p, kw))
        return {"pulse_id": "p"}

    c._emit = _cap_emit
    return c


def test_t10_metadata_chain_cortex_semantic_qica_hormones_pair(tmp_path, monkeypatch):
    import config as _cfg
    monkeypatch.setattr(_cfg, "ENABLE_M426_DIALOGUE_TRACE", True, raising=False)
    monkeypatch.setattr(_cfg, "ENABLE_M49313_LONG_CONTEXT", False, raising=False)
    c = _mk_cortex()
    cid = "ctx:web:m49424t10:star"
    session = "star_t10_sess"
    payload = {
        "content": "请确认明天上午的值班人员", "user_name": "星轨",
        "correlation_id": cid, "message_id": cid, "session_id": session,
        "actor_role": "star", "is_test": True, "source": "web_chat",
        "client_msg_id": "t10",
    }
    r = c._on_chat_message(payload)
    assert isinstance(r, dict) and r.get("status") == "classifying", r
    sem_ev = [(et, p) for et, p, _ in c.emitted if str(et) == str(Event.SEMANTIC_CLASSIFY)]
    assert len(sem_ev) == 1, c.emitted
    up = sem_ev[0][1]
    assert up.get("correlation_id") == cid, up
    assert up.get("is_test") is True, up
    assert up.get("session_id") == session, up
    assert tr.is_test_cid(cid) is True

    # 下游 SemanticComprehension → QICA 收到同一元数据
    qspy = _QicaSpy()
    sem = _mk_sem(tmp_path, monkeypatch, qica=qspy, real_local=True,
                  real_confidence=True)
    sr = sem._on_semantic_classify(dict(up))
    assert sr.get("status") == "classified", sr
    assert len(qspy.calls) == 1, qspy.calls
    q_in = qspy.calls[0]
    assert q_in.get("correlation_id") == cid and q_in.get("is_test") is True, q_in
    assert tr.is_test_cid(q_in.get("correlation_id")) is True

    # Hormones 入口收到同一上游元数据后隔离（不写时间线）
    h = _mk_hormones()
    hr = h.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": up.get("content"), "user_name": up.get("user_name"),
        "correlation_id": up.get("correlation_id"),
        "message_id": up.get("message_id"), "is_test": up.get("is_test"),
        "session_id": up.get("session_id")}})
    assert hr == {"status": "ignored_test"}, hr
    assert h._emotion_timeline == [] and h._emotion_history == []
    assert any("[A163][测试隔离]" in m and cid[:24] in m for _lv, m in h.logs), h.logs
