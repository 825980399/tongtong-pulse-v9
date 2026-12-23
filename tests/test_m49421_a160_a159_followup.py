# -*- coding: utf-8 -*-
"""★493.421 A160 测试经验隔离缺口 + A159 三项观察收口（T01~T07）。

全部真实调用目标函数/方法，经验池/trace 用 tmp_path 隔离；不写生产 data。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import InferenceEvent, LogLevel
from nucleus import dialogue_process_trace as tr
from nucleus._silent_except import silent_exc
from organs.core.PulseMotivationCycle import PulseMotivationCycle


class _RecPool:
    def __init__(self):
        self.records = []

    def record_experience(self, **kwargs):
        self.records.append(kwargs)


def _mk_mc(pool=None, logs=None):
    mc = PulseMotivationCycle.__new__(PulseMotivationCycle)
    if logs is None:
        logs = []
    mc._logs = logs
    mc._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    mc.experience_pool = pool if pool is not None else _RecPool()
    mc._last_inference_record_time = 0.0
    mc._inference_record_cooldown = 10.0
    return mc


def _reset_test_cids():
    try:
        with tr._M420_TEST_CIDS_LOCK:
            tr._M420_TEST_CIDS.clear()
    except Exception as _e_rc:
        silent_exc(_e_rc, where="test_m49421::reset_test_cids", level="debug")


def test_t01_motivation_result_test_cid_neutral_question_isolated():
    _reset_test_cids()
    logs = []
    mc = _mk_mc(logs=logs)
    cid = "ctx:web:t01:star"
    tr.mark_test_cid(cid, "star")
    r = mc.on_pulse({
        "event_type": InferenceEvent.RESULT,
        "payload": {
            "question": "请确认本周值班安排",  # 中性问题：不含 test/测试/模拟 等关键词
            "answer": "请于周四前确认。",
            "user_name": "星轨",
            "method": "contemplation",
            "confidence": 0.5,
            "correlation_id": cid,
        },
    })
    assert r == {"status": "ignored_test"}, r
    assert mc.experience_pool.records == [], "测试轮不得调用 record_experience"
    assert mc._last_inference_record_time == 0.0, "测试轮不得吃 10 秒节流窗口"
    _dbg = [m for lv, m in logs if "[A160][测试隔离]" in m and cid[:24] in m]
    assert _dbg, logs
    assert all(lv == LogLevel.DEBUG for lv, _m in logs if "[A160][测试隔离]" in _m)


def test_t02_motivation_result_real_cid_still_recorded():
    _reset_test_cids()
    mc = _mk_mc()
    cid = "ctx:web:t02:real"
    r = mc.on_pulse({
        "event_type": InferenceEvent.RESULT,
        "payload": {
            "question": "请确认本周值班安排",
            "answer": "请于周四前确认。",
            "user_name": "星轨",
            "method": "contemplation",
            "confidence": 0.5,
            "correlation_id": cid,
        },
    })
    assert r.get("status") == "recorded", r
    recs = mc.experience_pool.records
    assert len(recs) == 1, recs
    rec = recs[0]
    assert "请确认本周值班安排" in str(rec.get("content") or "")
    assert "contemplation" in str(rec.get("content") or "")
    assert r.get("mode") == "mid", r
    assert r.get("reward") == pytest.approx(0.5, abs=1e-6) or 0.3 <= float(r.get("reward")) <= 0.7
    assert isinstance(r.get("emotion_tags"), list) and r.get("emotion_tags")
    assert mc._last_inference_record_time > 0.0


def test_t03_motivation_real_pool_tmp_no_quarantine_and_is_test_flag(tmp_path):
    _reset_test_cids()
    from nucleus.mnemosyne.experience_pool import ExperiencePool
    pool = ExperiencePool(base_dir=str(tmp_path))
    logs = []
    mc = _mk_mc(pool=pool, logs=logs)
    cid = "ctx:web:t03:star"
    tr.mark_test_cid(cid, "star")
    q = "这是测试问题请确认本周值班安排"  # 旧路径会被污染守卫隔离
    r = mc._on_inference_result({
        "question": q, "answer": "测试答复", "user_name": "星轨",
        "method": "contemplation", "confidence": 0.5, "correlation_id": cid})
    assert r == {"status": "ignored_test"}
    assert list(tmp_path.rglob("quarantine_*.json")) == [], "测试轮不得产生隔离区文件"
    _pool_file = tmp_path / "experience_pool.json"
    if _pool_file.exists():
        assert q not in _pool_file.read_text(encoding="utf-8", errors="replace")
    # payload is_test 兜底（无 cid）
    r2 = mc._on_inference_result({
        "question": "另一个测试问题", "answer": "答", "user_name": "星轨",
        "method": "contemplation", "confidence": 0.5,
        "correlation_id": "", "is_test": True})
    assert r2 == {"status": "ignored_test"}, r2
    assert list(tmp_path.rglob("quarantine_*.json")) == []
    _pf = tmp_path / "experience_pool.json"
    if _pf.exists():
        assert "另一个测试问题" not in _pf.read_text(encoding="utf-8", errors="replace")
    assert mc._last_inference_record_time == 0.0


# ------------------------------------------------------------------ A159-O1 lung log helpers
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
        return {"adjusted": False, "old": 1, "new": 1, "reason": "test"}


def _mk_lung(monkeypatch, shadow=False, trunc=False):
    from organs.body.PulseLung import PulseLung, _m416_shadow_set
    l = PulseLung.__new__(PulseLung)
    logs = []
    l._logs = logs
    l._log = lambda lv, msg, *a, **k: logs.append((lv, str(msg)))
    l._channel_concurrency = lambda: None
    l._get_channel_health = lambda: None
    l._update_channel_health = lambda *a, **k: None
    l._record_channel_latency = lambda *a, **k: None
    l._m40_dep_tracking_enabled = lambda: False
    l._m40_trace_enabled = lambda: False
    l._m41_cache_observe_enabled = lambda: False
    l._gateway_channel = lambda: None
    l._is_advanced_task = lambda m: True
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

    def _call_ch(ch, prompt, **kw):
        if trunc:
            l._m360_reply_truncated = True
        return None

    l._call_channel = _call_ch
    channels = [{"name": "shadow-ch", "model": "m1", "api_url": "http://x",
                 "api_key": "k", "priority": 1}]
    monkeypatch.setattr(config, "get_active_channels", lambda *a, **k: list(channels),
                        raising=False)
    _m416_shadow_set(bool(shadow))
    return l, logs, _m416_shadow_set


def test_t04_lung_shadow_truncated_and_all_failed_logs_debug_shadow_prefix(monkeypatch):
    l, logs, set_shadow = _mk_lung(monkeypatch, shadow=True, trunc=True)
    try:
        out = l._call_via_channels("影子截断问题", "m1", caller="user_dialog")
        assert out is None
        _trunc = [(lv, m) for lv, m in logs if "结果被截断" in m]
        _all = [(lv, m) for lv, m in logs if "所有渠道均失败" in m]
        assert _trunc and all("[影子渠道]" in m for _lv, m in _trunc), _trunc
        assert all(lv == LogLevel.DEBUG for lv, _m in _trunc), _trunc
        assert _all and all("[影子渠道]" in m for _lv, m in _all), _all
        assert all(lv == LogLevel.DEBUG for lv, _m in _all), _all
        assert not any("[渠道] " in m and ("结果被截断" in m or "所有渠道均失败" in m)
                       for _lv, m in logs), logs
    finally:
        set_shadow(False)


def test_t05_lung_non_shadow_truncated_and_all_failed_logs_warning_channel(monkeypatch):
    l, logs, set_shadow = _mk_lung(monkeypatch, shadow=False, trunc=True)
    try:
        out = l._call_via_channels("真实截断问题", "m1", caller="user_dialog")
        assert out is None
        _trunc = [(lv, m) for lv, m in logs if "结果被截断" in m]
        _all = [(lv, m) for lv, m in logs if "所有渠道均失败" in m]
        assert any("[渠道] shadow-ch 结果被截断" in m for _lv, m in _trunc), _trunc
        assert all(lv == LogLevel.WARNING for lv, _m in _trunc), _trunc
        assert any("[渠道] 所有渠道均失败" in m for _lv, m in _all), _all
        assert all(lv == LogLevel.WARNING for lv, _m in _all), _all
        assert not any("[影子渠道]" in m for _lv, m in logs), logs
    finally:
        set_shadow(False)


def test_t06_web_thinking_strict_reply_to_and_no_bare_replies(tmp_path):
    from functions import web_chat as WC
    html = WC.WEB_CHAT_HTML
    assert "!reply.reply_to" not in html, "无 reply_to 的 initiative 不得消 thinking"
    assert "reply.reply_to &&" in html
    assert "reply.reply_to === pendingReplyTo" in html
    assert "reply.reply_to === pendingMessageId" in html
    assert "fetch('/replies')" not in html
    assert "fetch('/replies?since=" in html
    # node --check 仅在 Node 可用时执行
    _node = shutil.which("node")
    if _node:
        _m = re.search(r"<script>(.*?)</script>", html, re.DOTALL)
        assert _m, "页面 script 缺失"
        _js = tmp_path / "m49421_web_chat_page.js"
        _js.write_text(_m.group(1), encoding="utf-8")
        _cp = subprocess.run([_node, "--check", str(_js)], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=30)
        assert _cp.returncode == 0, _cp.stderr


# ------------------------------------------------------------------ A159-O3 source default
def _mk_cortex(monkeypatch, begun):
    from organs.brain.PulseCortex import PulseCortex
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
    c._latest_correlation_id = ""
    c._active_correlation_id = ""
    c._cancelled_correlations = __import__("collections").deque(maxlen=200)
    c._cancelled_correlation_set = set()
    c._dialog_output_done = __import__("collections").deque(maxlen=200)
    c._dialog_output_done_set = set()
    c._dialog_max_queue = 8
    c._dialog_guard_stats = {"checked": 0, "dropped_cancelled": 0,
                             "dropped_stale": 0, "queued": 0, "hint_sent": 0}
    c._turn_emit_lock = threading.Lock()
    c._turn_emit_seen = {}
    c._turn_emit_dedup_count = 0
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._fallback_intent = lambda content: "知识"
    c._route_by_intent = lambda *a, **k: {"status": "routed_stub"}
    c._emit = lambda *a, **k: {"pulse_id": "stub"}
    monkeypatch.setattr(config, "ENABLE_M493_SELF_QUERY_FASTPATH", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_M4937_SELF_QUERY_SHADOW", False, raising=False)

    def _fake_begin(cid, question, user_name="", **extra):
        begun.append({"cid": cid, "question": question, "user_name": user_name,
                      "extra": dict(extra)})

    monkeypatch.setattr(tr, "begin", _fake_begin)
    import organs.brain.PulseCortex as _pcm
    monkeypatch.setattr(_pcm, "tap_publish", lambda *a, **k: None)
    return c


def test_t07_cortex_source_default_chat_event_and_web_chat_kept(monkeypatch):
    _reset_test_cids()
    begun = []
    c = _mk_cortex(monkeypatch, begun)
    # 无 source 的旧入口（PulseEars._emit_voice_message / chat_service 形态）
    cid_voice = "ctx:voice:t07"
    c._on_chat_message({
        "content": "语音入口问题", "user_name": "星轨",
        "correlation_id": cid_voice,
    })
    assert len(begun) == 1 and begun[-1]["cid"] == cid_voice, begun
    assert begun[-1]["extra"].get("source") == "chat_event", begun[-1]
    assert c._m345_dialog_ctx[cid_voice]["source"] == "chat_event"
    assert c._pending_messages[cid_voice]["source"] == "chat_event"
    # Web 形态显式 source=web_chat 原样保留
    cid_web = "ctx:web:t07"
    c._on_chat_message({
        "content": "Web问题", "user_name": "星轨",
        "correlation_id": cid_web, "source": "web_chat",
        "message_id": cid_web, "session_id": "sid_t07", "is_test": True,
    })
    assert len(begun) == 2 and begun[-1]["cid"] == cid_web, begun
    assert begun[-1]["extra"].get("source") == "web_chat", begun[-1]
    assert c._m345_dialog_ctx[cid_web]["source"] == "web_chat"
    assert c._pending_messages[cid_web]["source"] == "web_chat"
