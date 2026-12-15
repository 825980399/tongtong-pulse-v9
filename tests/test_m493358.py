# -*- coding: utf-8 -*-
import json, os, time
import pytest
from nucleus.senses.c_ext_guard import sensory_bridge_enabled, should_skip_local_ext


def test_a130_finalize_four_paths(tmp_path, monkeypatch):
    import main
    logs = tmp_path / "logs"; logs.mkdir(exist_ok=True)
    data = tmp_path / "data"; data.mkdir(exist_ok=True)
    alive = data / "alive.json"; alive.write_text(json.dumps({"pid": 1, "clean_exit": False}), encoding="utf-8")
    marker = data / "runtime_started.json"; marker.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PULSE_RUNTIME_STARTED_PATH", str(marker))
    monkeypatch.setenv("PULSE_ALIVE_PATH", str(alive))
    for reason in ("normal_exit", "keyboard_interrupt", "self_restart", "uncaught_exception"):
        marker.write_text("{}", encoding="utf-8")
        alive.write_text(json.dumps({"pid": 1, "clean_exit": False}), encoding="utf-8")
        main._finalize_exit(reason, logs_dir=str(logs), data_dir=str(data))
        assert not marker.exists(), reason
        assert json.loads(alive.read_text(encoding="utf-8"))["clean_exit"] is True
    lines = (logs / "exit_reason.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 4
    assert any("normal_exit" in x for x in lines) and any("self_restart" in x for x in lines)


def test_a131_bridge_skip_gate(monkeypatch):
    monkeypatch.setenv("PULSE_SENSORY_BRIDGE", "1")
    logs = []
    assert should_skip_local_ext("PulseEyes", "cv2.VideoCapture", logs.append) is True
    assert any("A131" in x for x in logs)
    monkeypatch.setenv("PULSE_SENSORY_BRIDGE", "0")
    assert sensory_bridge_enabled() is False
    assert should_skip_local_ext("PulseEyes", "cv2.VideoCapture", logs.append) is False
