# -*- coding: utf-8 -*-
"""493.336：fanout 判定链路（出口 emitted + 三档判定）。"""
import threading

from nucleus.field.InfoField import InfoField
from organs.core.PulseMetricsCollector import _m493336_fanout_judge


def _field():
    f = InfoField.__new__(InfoField)
    f._m488_lock = threading.Lock()
    f._m488_fanout_lock = threading.Lock()
    f._fanout_current = {}
    f._fanout_baseline = {}
    f._fanout_high_since = {}
    f._event_publish_count = {}
    f._m488_fanout_on = lambda: True
    return f


def test_j1_1_stats_carry_emitted():
    f = _field()
    f._event_publish_count = {"a": 3, "b": 10}
    f._fanout_baseline = {"a": 23.0, "b": 23.0}
    f._fanout_current = {"b": 1.0}
    s = f.get_fanout_stats()
    assert s["a"]["emitted"] == 3
    assert s["b"]["emitted"] == 10
    assert "baseline_ewma" in s["a"] and "baseline_7d" not in s["a"]


def test_j1_2_all_cold_no_judgement():
    stats = {"a": {"current": 0.0, "baseline_ewma": 23.0, "emitted": 0},
             "b": {"current": 0.0, "baseline_ewma": 2.0, "emitted": 0}}
    n, zero, frac, _nb = _m493336_fanout_judge(stats)
    assert (n, zero, frac) == (0, 0, 0.0)


def test_j1_3_true_zero_is_counted():
    stats = {"a": {"current": 0.0, "baseline_ewma": 23.0, "emitted": 10}}
    n, zero, frac, _nb = _m493336_fanout_judge(stats)
    assert (n, zero, frac) == (1, 1, 1.0)


def test_j1_4_normal_event_not_flagged():
    # ★基线取 1.0：current=1.0 ⇒ 比值 1.0（任务书此处沿用 23.0 与"正常"自相矛盾）
    stats = {"a": {"current": 1.0, "baseline_ewma": 1.0, "emitted": 10}}
    n, zero, frac, _nb = _m493336_fanout_judge(stats)
    assert (n, zero, frac) == (1, 0, 0.0)
