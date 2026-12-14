# -*- coding: utf-8 -*-
from organs.brain.PulseCortex import PulseCortex
from nucleus.const import MouthEvent
import base.BasePulseOrgan as B


def test_emit_calls_ledger_once_for_speak(monkeypatch):
    calls = []
    monkeypatch.setattr(B.BasePulseOrgan, "_emit", lambda self, *a, **k: "ok")
    c = PulseCortex.__new__(PulseCortex)
    c._m345_ledger_dialog = lambda *a, **k: calls.append(1)
    assert c._emit(MouthEvent.SPEAK, {"content": "x"}) == "ok"
    assert len(calls) == 1


def test_emit_skips_ledger_for_other_events(monkeypatch):
    calls = []
    monkeypatch.setattr(B.BasePulseOrgan, "_emit", lambda self, *a, **k: "ok")
    c = PulseCortex.__new__(PulseCortex)
    c._m345_ledger_dialog = lambda *a, **k: calls.append(1)
    c._emit("other.event", {"content": "x"})
    assert calls == []
