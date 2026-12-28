# -*- coding: utf-8 -*-
"""493.468 A194：事件契约/空转闭环 + 控制动作 publish。"""
from __future__ import annotations

import copy
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import (
    ControllerEvent,
    EvolutionEvent,
    KnowledgeEvent,
    LegsEvent,
    MouthEvent,
)
from nucleus.chronos.TimeCore import TimeCore
from nucleus.pulse.PulseCore import PulseCore
from nucleus.self_index import action_executor as AE
from organs.body.PulseHeart import PulseHeart
from organs.brain.PulseCortex import PulseCortex
from organs.brain.PulseSubconscious import PulseSubconscious
from organs.genetic.PulseDNARepair import PulseDNARepair
from organs.genetic.PulseEvolution import PulseEvolution
from organs.immune.PulseSkin import PulseSkin
from organs.motor.PulseLegs import PulseLegs
from organs.motor.PulseMouth import PulseMouth

_FAKE_TASKS = ("skin_review_patch", "dna_repair_fix", "evolution_mutate")
_FAKE_EVENTS = ("skin.review_patch", "dna_repair.fix", "evolution.mutate")


# ================================================================ A194-1
def test_t01_three_fake_tasks_removed_from_config_heart_timecore(monkeypatch):
    cfg = getattr(config, "TIMECORE_SCHEDULE_CONFIG", {}) or {}
    for tid in _FAKE_TASKS:
        assert tid not in cfg, f"配置仍含伪定时任务 {tid}"
    assert len(cfg) == 29, len(cfg)

    # Heart 注册不再含三任务，调度一周期不发射三事件
    # （关掉 TimeCore 接管以观察 Heart 自身注册清单；只影响本测试进程内配置）
    monkeypatch.setattr(config, "ENABLE_TIMECORE_ACTIVE_SCHEDULE", False)
    monkeypatch.setattr(PulseHeart, "_m365_start_watchdog", lambda self: None)
    h = PulseHeart("心脏")
    emitted = []
    h._emit = lambda et, payload=None, **k: emitted.append((et, dict(payload or {})))
    h.start()
    for tid in _FAKE_TASKS:
        assert tid not in h._scheduled_tasks, tid
    assert len(h._scheduled_tasks) == 19, sorted(h._scheduled_tasks)
    for info in h._scheduled_tasks.values():
        info["last_run"] = 0.0
    h._check_scheduled_tasks()
    assert emitted, "调度周期应有真实任务到期"
    assert not any(et in _FAKE_EVENTS for et, _p in emitted), emitted
    assert all(p == {"task_id": p.get("task_id"), "last_run": p.get("last_run"),
                     "scheduled_at": p.get("scheduled_at")} for _et, p in emitted)

    # TimeCore 托管任务不再含三任务，调度不发射三事件
    tc = TimeCore()
    tc._managed_tasks.clear()
    tc._init_managed_tasks()
    for tid in _FAKE_TASKS:
        assert tid not in tc._managed_tasks, tid
    assert len(tc._managed_tasks) == 29, len(tc._managed_tasks)
    published = []

    class _FakeField:
        def publish(self, pulse):
            published.append(pulse)

    import nucleus.field.InfoField as _ifmod
    monkeypatch.setattr(_ifmod, "get_info_field", lambda: _FakeField())
    for info in tc._managed_tasks.values():
        info["last_run"] = 0.0
    tc._dispatch_managed_tasks()
    assert published, "托管任务到期应有真实发布"
    assert not any(p.get("event_type") in _FAKE_EVENTS for p in published)
    assert all(set((p.get("payload") or {}).keys()) == {"task_id", "last_run", "scheduled_at"}
               for p in published)


def test_t02_handlers_empty_payload_skipped_and_evolution_placeholder():
    skin = PulseSkin("皮肤")
    r1 = skin._on_review_patch({})
    assert r1 == {"status": "skipped", "reason": "空代码"}, r1
    assert skin._review_count == 0

    dna = PulseDNARepair("DNA修复")
    r2 = dna._on_fix({})
    assert r2 == {"status": "skipped", "reason": "空错误消息"}, r2
    assert dna._fix_count == 0

    evo = PulseEvolution("进化")
    r3 = evo._on_mutate({})
    assert r3.get("status") == "skipped", r3
    st = evo.get_stats()
    assert st.get("placeholder") is True
    assert st.get("wired_to_runtime_params") is False
    before = copy.deepcopy(getattr(config, "RUNTIME_PARAMS", {}))
    evo._on_mutate({"param_name": "heartbeat_interval", "new_value": 20.0, "reason": "t"})
    evo._on_save_blueprint({})
    after = getattr(config, "RUNTIME_PARAMS", {})
    assert after == before, "PulseEvolution 不得写 RUNTIME_PARAMS"
    st2 = evo.get_stats()
    assert st2.get("placeholder") is True and st2.get("wired_to_runtime_params") is False


# ================================================================ A194-2
class _TempField:
    def __init__(self):
        self.consumers = {}
        self.published = []

    def register(self, event_type, fn):
        self.consumers.setdefault(event_type, []).append(fn)

    def publish(self, pulse):
        self.published.append(pulse)
        et = pulse.get("event_type", "")
        for fn in self.consumers.get(et, []):
            fn(pulse)
        if self.consumers.get(et):
            from utils.pulse_tracer import log_receive
            log_receive("测试消费者", et, pulse.get("source_organ", ""),
                        pulse.get("pulse_id", ""))


def test_t03_action_executor_control_publish_real_consumer_and_honest(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49310_HONEST_RETURN", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49311_CONTROL_TYPED", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_ACTION_AUDIT", False, raising=False)
    monkeypatch.setattr(config, "DEBUG_PULSE_TRACE", True, raising=False)
    monkeypatch.setattr(AE, "_AUDIT_PATH", str(tmp_path / "audit.jsonl"))

    import nucleus.field.InfoField as _ifmod
    field = _TempField()
    monkeypatch.setattr(_ifmod, "get_info_field", lambda: field)
    old_pc = getattr(PulseCore, "_instance", None)
    pc = PulseCore()
    PulseCore._instance = pc
    try:
        hit = []
        field.register("mouth.speak", lambda p: hit.append(p))
        r = AE.execute_action("mouth_speak", {"content": "hi"})
        assert r["ok"] is True and r["executed"] is True and r["emitted"] is True, r
        assert r["verified"]["consumed"] is True, r
        assert len(hit) == 1 and len(field.published) == 1
        assert field.published[0].get("event_type") == "mouth.speak"

        # 无消费者：emitted/executed=True，但 consumed/ok=False
        field2 = _TempField()
        monkeypatch.setattr(_ifmod, "get_info_field", lambda: field2)
        r2 = AE.execute_action("digest_submit", {"payload": "x"})
        assert r2["emitted"] is True and r2["executed"] is True, r2
        assert r2["verified"]["consumed"] is False
        assert r2["ok"] is False, r2

        # get_info_field 返回 None：诚实 ok=False/emitted=False，不伪造消费
        monkeypatch.setattr(_ifmod, "get_info_field", lambda: None)
        r3 = AE.execute_action("mouth_speak", {"content": "hi"})
        assert r3["ok"] is False and r3["blocked"] is True, r3
        assert r3["emitted"] is False
        assert r3["verified"]["consumed"] is False

        # emit 返回空/None：诚实 ok=False/emitted=False
        class _NullCore:
            def emit(self, *a, **k):
                return None

        PulseCore._instance = _NullCore()
        r4 = AE.execute_action("mouth_speak", {"content": "hi"})
        assert r4["ok"] is False and r4["blocked"] is True, r4
        assert r4["emitted"] is False
        assert r4["verified"]["consumed"] is False
    finally:
        PulseCore._instance = old_pc


# ================================================================ A194-3
def test_t04_cortex_whitecell_errors_repaired_key_compat():
    c = PulseCortex.__new__(PulseCortex)
    c._latest_reports = {}
    logs = []
    c._log = lambda lv, msg, *a, **k: logs.append(str(msg))
    r1 = c._on_white_cell_scan_result({"errors_found": 3, "errors_repaired": 2})
    assert r1["repaired"] == 2, r1
    assert any("已修复 2 处" in m for m in logs), logs
    r2 = c._on_white_cell_scan_result({"errors_found": 2, "repaired": 2})
    assert r2["repaired"] == 2
    logs.clear()
    r3 = c._on_white_cell_scan_result({"errors_found": 0, "errors_repaired": 0})
    assert r3["repaired"] == 0
    assert logs == [], logs


# ================================================================ A194-4
def test_t05_mouth_question_backfill_before_enhance_and_explicit_priority():
    from nucleus import reply_history as rh

    class _Expr:
        def __init__(self):
            self.seen = []

        def enhance(self, **kw):
            self.seen.append(kw.get("question"))
            return kw.get("answer", "")

    def _mk_mouth():
        m = PulseMouth("嘴巴")
        m.emits = []
        m._log = lambda *a, **k: None
        m._emit = lambda et, payload=None, **k: m.emits.append((et, dict(payload or {}), k))
        m._speak_tts = lambda t: None
        m._filter_personality = lambda t: t
        m._apply_relationship_guidance = lambda ans, *a, **k: ans
        m._m383_sanitize_final = lambda t, is_emotional=False: t
        m.expression = _Expr()
        return m

    cid1 = "cid_a194_4_known_1"
    rh.register_question(cid1, "问题X", "小林")
    m1 = _mk_mouth()
    m1.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "content": "这是一段足够长的回复内容，用于验证问题回填逻辑。",
        "source": "cortex", "user_name": "小林", "correlation_id": cid1}})
    assert m1.expression.seen and m1.expression.seen[-1] == "问题X", m1.expression.seen
    rep1 = [p for et, p, _ in m1.emits if et == MouthEvent.REPLY][-1]
    assert rep1.get("question") == "问题X", rep1

    # 显式 question 优先
    cid2 = "cid_a194_4_known_2"
    rh.register_question(cid2, "登记问题", "小林")
    m2 = _mk_mouth()
    m2.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "content": "这是一段足够长的回复内容，用于验证显式问题优先。",
        "source": "cortex", "user_name": "小林", "correlation_id": cid2,
        "question": "显式问题"}})
    assert m2.expression.seen[-1] == "显式问题"
    rep2 = [p for et, p, _ in m2.emits if et == MouthEvent.REPLY][-1]
    assert rep2.get("question") == "显式问题"

    # 未知 cid 不崩且保持空串
    m3 = _mk_mouth()
    m3.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {
        "content": "这是一段足够长的回复内容，用于验证未知会话不崩溃。",
        "source": "cortex", "user_name": "小林", "correlation_id": "cid_a194_4_unknown"}})
    assert m3.expression.seen[-1] == ""
    rep3 = [p for et, p, _ in m3.emits if et == MouthEvent.REPLY][-1]
    assert rep3.get("question") == ""


# ================================================================ A194-5
def test_t06_subconscious_only_open_url_and_legs_fetch_target(monkeypatch):
    # Legs: 空目标 skipped 且零副作用
    legs = PulseLegs.__new__(PulseLegs)
    legs._cooldown_until = 0.0
    legs._fetch_count = 0
    legs._source_index = 0
    legs._trending_sources = ["https://trend.example/1", "https://trend.example/2"]
    legs._success_count = 0
    legs._consecutive_failures = 0
    legs._log = lambda *a, **k: None
    legs._emit = lambda et, payload=None, **k: legs_emits.append((et, dict(payload or {})))
    legs_emits = []
    legs._is_system_busy = lambda: False
    legs._is_load_critical = lambda: False
    legs._m493118_audit = lambda *a, **k: None
    legs._handle_failure = lambda *a, **k: None
    fetched = []
    legs._fetch_url = lambda url: (fetched.append(url), "抓取到的网页正文内容")[1]
    outcomes = []
    import nucleus.knowledge.KnowledgeAcquisitionRouter as _kar
    monkeypatch.setattr(_kar, "report_browser_outcome", lambda ok: outcomes.append(ok))

    r0 = legs._on_fetch({})
    assert r0 == {"status": "skipped", "reason": "no_target"}, r0
    assert fetched == [] and outcomes == []
    assert legs._fetch_count == 0 and legs._source_index == 0

    r1 = legs._on_fetch({"topic": "量子计算"})
    assert r1.get("status") == "success", r1
    assert len(fetched) == 1
    url = fetched[0]
    assert url.startswith("https://lite.duckduckgo.com/lite/?q=")
    assert "%E9%87%8F%E5%AD%90%E8%AE%A1%E7%AE%97" in url
    assert "trend.example" not in url
    assert legs._fetch_count == 1 and legs._source_index == 0
    kn = [p for et, p in legs_emits if et == "digest.knowledge"]
    assert kn and kn[-1].get("source_url") == url and kn[-1].get("view_mode") == "OUTER_VIEW"
    assert outcomes == [True]

    # Subconscious 深度探索：只发 OPEN_URL，不发 LegsEvent.FETCH
    sub = PulseSubconscious("潜意识")
    sub_emits = []
    sub._emit = lambda et, payload=None, **k: sub_emits.append((et, dict(payload or {})))
    sub._log = lambda *a, **k: None
    sub._running = True
    sub._user_present = False
    sub._last_interaction_time = time.time()
    sub._express_urge_level = 0.0
    sub._current_interval = 300
    sub._min_interval = 60
    sub._max_interval = 3600
    sub._life_state = "静默"
    sub._sharing_material_pool = []
    sub._deep_exploration_queue = ["量子计算"]
    sub._deep_exploration_counts = {}
    sub._exploration_log = {}
    sub._low_quality_directions = {}
    sub._exploration_count = 0
    sub._update_life_state = lambda: None
    sub._get_current_emotion = lambda: "中性"
    sub._get_emotion_intensity = lambda: 0.0
    sub._get_emotion_trend_data = lambda: {"direction": "stable", "rate": 0.0}
    sub._trigger_cognitive_play = lambda: None
    sub._trigger_creative_insight = lambda: None
    sub._m183_observations_tick = lambda: None
    sub._trigger_inspiration_surge = lambda: None
    sub._trigger_free_association = lambda: None
    sub._trigger_cognitive_cross_pollination = lambda: None
    sub._try_deep_sharing = lambda: None
    sub._check_idle_behaviors = lambda: None
    sub._trigger_dream = lambda: None
    sub._trigger_soliloquy = lambda: None
    sub._trigger_internal_rehearsal = lambda: None
    sub._adjust_interval = lambda: None
    sub._schedule_next_exploration = lambda: None
    sub._extract_topic_keywords = lambda t: ["量子计算"]

    class _PC:
        def emit(self, **kw):
            return {"pulse_id": "p", **kw}

    class _IF:
        def __init__(self):
            self.published = []

        def publish(self, pulse):
            self.published.append(pulse)

        def get_current(self, event_type):
            return None

    sub.pulse_core = _PC()
    sub.info_field = _IF()
    sub._on_curiosity_tick({})
    evs = [et for et, _p in sub_emits]
    pub_evs = [p.get("event_type") for p in sub.info_field.published]
    assert LegsEvent.FETCH not in evs and LegsEvent.FETCH not in pub_evs, (evs, pub_evs)
    assert ControllerEvent.OPEN_URL in pub_evs, (evs, pub_evs)
    open_p = [p.get("payload", {}) for p in sub.info_field.published
              if p.get("event_type") == ControllerEvent.OPEN_URL][-1]
    assert "量子计算" in open_p.get("url", "")
    assert open_p.get("search_topic") == "量子计算"
