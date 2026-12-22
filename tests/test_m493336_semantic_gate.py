# -*- coding: utf-8 -*-
"""493.337：语义病灶七刀离线用例（J1/J2/J3/J4/J5/J6/J7）。"""
import os

import pytest

from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as PSC
from organs.brain.PulseCortex import PulseCortex
from organs.brain.pulse_inner_world_knowledge import _m337_is_relative_time
from organs.core.PulseMetricsCollector import _m493336_fanout_judge
from nucleus.evolution.pending_write import _m336_origin_for, _m336_tag_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Log:
    def __init__(self):
        self.rows = []

    def __call__(self, level, msg, *a, **k):
        self.rows.append(str(msg))


def _psc(monkeypatch=None, fail_json=False):
    o = PSC.__new__(PSC)
    o._intent_enum = None
    o._log = _Log()
    if fail_json:
        import json as _j
        monkeypatch.setattr(_j, "load", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad")))
    return o


def test_j1_1_intent_enum_from_hierarchy():
    from nucleus.qica.IntentChannels import ALL_INTENTS
    o = _psc()
    e = o._get_intent_enum()
    # ★493.413：真值源 ALL_INTENTS 当前 26 项（新增 子代理任务/自我查询）
    assert len(e) == len(ALL_INTENTS) == 26, e
    assert "子代理任务" in e and "自我查询" in e
    assert all(x in e for x in ALL_INTENTS)
    p = o._build_semantic_prompt("你好", e)
    for _need in ("状态查询", "请求帮助", "否定质疑", "子代理任务", "自我查询"):
        assert _need in p, _need


def test_j1_2_fallback_ten_with_warning(monkeypatch):
    o = _psc(monkeypatch, fail_json=True)
    e = o._get_intent_enum()
    assert len(e) == 10
    assert any("回落" in r for r in o._log.rows)


def test_j2_1_local_correct_not_overridden():
    ok, why = PSC._m337_override_allowed("状态查询", 0.475, "身份确认", 0.40,
                                         ["状态查询", "身份确认"])
    assert ok is False and why == "conf_gap"


def test_j2_2_invalid_intent_dropped():
    ok, why = PSC._m337_override_allowed("状态查询", 0.30, "闲聊", 0.99,
                                         ["状态查询", "身份确认"])
    assert ok is False and why == "enum_invalid"


def test_j2_3_no_fake_confidence():
    src = open(os.path.join(ROOT, "organs", "brain",
                            "PulseSemanticComprehension.py"), encoding="utf-8").read()
    assert "max(confidence, 0.75)" not in src


def test_j3_relative_time_four_cases():
    assert _m337_is_relative_time("你最近在学习什么") is False
    assert _m337_is_relative_time("你最近怎么样") is True   # 早于本分支的元对话分支先接住
    assert _m337_is_relative_time("你最近几天在做什么") is True
    assert _m337_is_relative_time("你上个月学了什么") is True


def test_j4_three_distinct_fallbacks_no_digits():
    import re
    outs = {}
    _pc338 = PulseCortex.__new__(PulseCortex)
    for i in range(40):
        q = f"问题{i}"
        outs.setdefault(_pc338._m337_timeout_fallback(q, 0), q)
        if len(outs) == 3:
            break
    assert len(outs) == 3
    for t in outs:
        assert not re.search(r"\d{3,}", t), t


def test_j5_publish_count_under_m488_lock():
    import re
    src = open(os.path.join(ROOT, "nucleus", "field", "InfoField.py"), encoding="utf-8").read()
    assert re.search(
        r"with self\._m488_lock:\s+self\._event_publish_count\[event_type\]", src)


def test_j6_nobase_counted():
    n, zero, frac, nobase = _m493336_fanout_judge(
        {"a": {"current": 0.0, "baseline_ewma": 0.0, "emitted": 99}})
    assert (n, zero, frac, nobase) == (0, 0, 0.0, 1)


def test_j7_unknown_rejudged_to_prod():
    rows = [{"id": "x", "file": "nucleus/diagnostics.py", "origin": "unknown"}]
    _m336_tag_origin(rows)
    assert rows[0]["origin"] == "prod"
    assert _m336_origin_for("tests/a.py") == "pytest"
