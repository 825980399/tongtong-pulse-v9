# -*- coding: utf-8 -*-
import threading
from organs.body.PulseBloodVessel import PulseBloodVessel


def _v():
    v = PulseBloodVessel.__new__(PulseBloodVessel)
    v.is_running = True
    v._organ_last_active = {}
    v._organ_pulse_count = {}
    v._lock = threading.Lock()
    v._beat_count = 0
    v._check_interval = 1
    v._log = lambda *a, **k: None
    v._run_patrol = lambda p: {"patrol": "ok"}
    return v


def _p(src=None, et="x"):
    d = {"event_type": et, "pulse_id": "p1"}
    if src is not None:
        d["source_organ"] = src
    return d


def test_missing_source_not_tracked():
    v = _v(); v.on_pulse(_p())
    assert "unknown" not in v._organ_last_active


def test_empty_and_literal_unknown_not_tracked():
    v = _v(); v.on_pulse(_p("")); v.on_pulse(_p("unknown"))
    assert v._organ_last_active == {}


def test_normal_and_main():
    v = _v(); v.on_pulse(_p("胃")); assert "胃" in v._organ_last_active
    v.on_pulse(_p("main")); assert "main" not in v._organ_last_active


def test_heart_patrol_still_runs_without_source():
    v = _v(); out = v.on_pulse(_p(None, "heart.beat"))
    assert out == {"patrol": "ok"} and v._beat_count == 1
