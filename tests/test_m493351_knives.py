# -*- coding: utf-8 -*-
import json, logging, os, threading, time
import pytest
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as P
import organs.brain.PulseSemanticComprehension as sem
from organs.brain.pulse_inner_world_support import PulseInnerWorldSupportMixin as M


def test_j8_a104_same_intent_warns(monkeypatch):
    import nucleus.logger as _lg
    rows = []
    class _L:
        def warning(self, msg, *a):
            rows.append(msg % a if a else msg)
    monkeypatch.setattr(_lg, "get_module_logger", lambda name: _L())
    sem._M351_SAME_WIN.clear()
    for _ in range(5):
        assert P._m337_override_allowed("元认知报告", 0.8, "元认知报告", 0.80,
                                        ["元认知报告"]) == (False, "same_intent")
    assert any("[493.351][A104]" in x and "连续5次" in x for x in rows)


def test_j9_different_still_gap(monkeypatch):
    sem._M348_WIN.clear(); sem._M351_SAME_WIN.clear()
    assert P._m337_override_allowed("一般对话", 0.9, "知识查询", 0.2,
                                    ["知识查询"]) == (False, "conf_gap")


def _sup():
    o = M.__new__(M)
    o._inference_count = 0
    o._log = lambda *a, **k: None
    o._log_ignored_exception = lambda *a, **k: None
    o._QICA_METHOD_HANDLERS = {"health_check": "_h"}
    o._h = lambda q: "这是一段超过二十个字的真实元认知报告内容，用于确认采纳后立即发出回答。"
    emitted = []
    o._emit = lambda et, payload, **kw: emitted.append((et, payload, kw))
    o._m351_active_cid = "cid-real-1"
    return o, emitted


def test_j5_a89_adopt_emits_immediately():
    o, em = _sup()
    o._execute_qica_method("health_check", "你能说明一下当前状态吗", cid="cid-real-1")
    assert len(em) == 1
    et, payload, _ = em[0]
    assert payload["source"] == "b2_adopted" and payload["correlation_id"] == "cid-real-1"
    assert payload["content"].startswith("这是一段超过二十个字")


def test_j7_a89_cid_guard_blocks_old():
    o, em = _sup()
    o._m351_active_cid = "cid-real-1"
    o._execute_qica_method("health_check", "旧问题的状态查询", cid="cid-old")
    assert em == []


def test_j6_no_adopt_no_emit():
    o, em = _sup(); o._h = lambda q: "短"
    o._execute_qica_method("health_check", "状态")
    assert em == []


def test_j10_j11_a95_baseline_and_preset(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSE_PERSONA_PATH", str(tmp_path / "personas.json"))
    monkeypatch.setenv("PULSE_PERSONA_ALLOW_TEST_WRITE", "1")
    from organs.identity.PulseSelfAwareness import PulseSelfAwareness
    o = PulseSelfAwareness.__new__(PulseSelfAwareness)
    o._personas = {}; o._persona_path = str(tmp_path / "personas.json")
    o._log = lambda *a, **k: None
    o._init_preset_personas()
    o._save_personas_to_disk()
    with open(tmp_path / "personas.json", encoding="utf-8") as f:
        d = json.load(f)
    assert {"小林", "路灯", "<CREATOR_DAUGHTER>", "星轨"} <= set(d)
    assert o._infer_relation_type(o._personas["星轨"]["dimensions"], "partner") == "partner"
