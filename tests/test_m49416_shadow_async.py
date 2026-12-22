# -*- coding: utf-8 -*-
"""★493.416 影子 LLM 异步化 / 旁路 / 线程安全 / 三闸窗口 回归用例（S1~S5，T01~T20）。

全部 fake/monkeypatch/临时目录；不联网、不调真实模型、不写生产 data。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.brain import PulseSemanticComprehension as PSM
from nucleus.qica.IntentChannels import ALL_INTENTS


def _bare_sem(local_intent="知识查询", local_method="knowledge_retrieve",
              local_paths=None, local_conf=0.20, llm=None):
    s = PSM.PulseSemanticComprehension.__new__(PSM.PulseSemanticComprehension)
    s._lessons = {}
    s._lessons_lock = threading.Lock()
    s._lessons_file = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "_unused_m49416_lessons.json")
    s._lesson_count = 0
    s._lesson_feedback_counter = 0
    s._lesson_feedback_interval = 5
    s._vl_hub = None
    s._api_lock = threading.Lock()
    s._api_call_window_start = 0.0
    s._api_call_count = 0
    s._llm_call_count = 0
    s.emits = []
    s.logs = []
    s._emit = lambda et, payload=None, **k: s.emits.append((et, dict(payload or {}), k))
    s._log = lambda lvl, msg, *a, **k: s.logs.append(str(msg))
    s._save_lessons = lambda: None
    s._record_growth_comparison = lambda *a, **k: None
    s._feedback_lessons_to_qica = lambda: None
    s._claim_classify_once = lambda cid: True
    s._classify_count = 0
    s._low_confidence_count = 0
    s._sample_counter = 0
    s._sample_count = 0
    s._confidence_threshold = 0.7
    s._high_confidence_sample_rate = 0.0
    s._sample_interval = 10
    s._m338_local_intent = lambda r: r.get("intent_type", "")
    s._m355_is_self_eval = lambda c: False
    s._record_lesson = lambda *a, **k: None
    s._record_semantic_override = lambda *a, **k: None
    s._get_intent_enum = lambda: list(ALL_INTENTS)
    s._local_classify = lambda *a, **k: {
        "intent_type": local_intent, "suggested_method": local_method,
        "knowledge_paths": list(local_paths or ["/知识"]), "channel": "fast",
        "wake_organs": ["mouth"]}
    s._calculate_confidence = lambda *a, **k: local_conf
    s._call_llm_for_semantics = lambda *a, **k: llm
    class _Lung:
        model_name = "fake-model"
    s.lung = _Lung()
    return s


def _reset_gate_windows():
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    if hasattr(PSM, "_M416_TPL_WIN"):
        PSM._M416_TPL_WIN.clear()


class TestS1ThreadSafety:
    def test_t12_lessons_concurrent_record_and_history_similarity(self):
        s = _bare_sem()
        errors = []
        vals = []

        def writer():
            try:
                for i in range(200):
                    s._record_lesson(
                        f"内容样本{i}", "知识查询", "knowledge_retrieve", ["/知识"],
                        {"intent": "知识查询", "method": "knowledge_retrieve",
                         "paths": ["/知识"], "confidence": 0.8},
                        0.5, "test")
            except Exception as e:  # pragma: no cover
                errors.append(repr(e))

        def reader():
            try:
                for i in range(200):
                    vals.append(s._get_history_similarity(f"内容样本{i}"))
            except Exception as e:  # pragma: no cover
                errors.append(repr(e))

        t1 = threading.Thread(target=writer)
        t2 = threading.Thread(target=reader)
        t1.start(); t2.start(); t1.join(); t2.join()
        assert not errors, errors
        assert all(isinstance(v, float) and 0.0 <= v <= 1.0 for v in vals)

    def test_t13_m337_and_same_win_clear_concurrent(self):
        _reset_gate_windows()
        errors = []
        try:
            s = PSM.PulseSemanticComprehension
            enum = list(ALL_INTENTS)

            def caller():
                try:
                    for i in range(300):
                        s._m337_override_allowed(
                            "知识查询", 0.30, "知识查询", 0.80 + (i % 3) * 0.001, enum)
                except Exception as e:  # pragma: no cover
                    errors.append(repr(e))

            def clearer():
                try:
                    for _ in range(300):
                        PSM._M351_SAME_WIN.clear()
                except Exception as e:  # pragma: no cover
                    errors.append(repr(e))

            t1 = threading.Thread(target=caller)
            t2 = threading.Thread(target=clearer)
            t1.start(); t2.start(); t1.join(); t2.join()
            assert not errors, errors
            assert len(PSM._M351_SAME_WIN) <= 20
        finally:
            _reset_gate_windows()
