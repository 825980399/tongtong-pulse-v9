# -*- coding: utf-8 -*-
"""★493.251：胃 RAW 分支跳过矛盾 payload，不落节点。"""
from nucleus.const import KnowledgeEvent
from organs.body.PulseStomach import PulseStomach


class _Ctrl:
    def register(self, *a, **k):
        return None

    def should_execute(self, *a, **k):
        return True


def _stomach(monkeypatch):
    s = PulseStomach.__new__(PulseStomach)
    s._log = lambda *a, **k: None
    monkeypatch.setattr("nucleus.runtime_metrics.get_adaptive_controller", lambda: _Ctrl())
    return s


def test_contradiction_raw_skipped(monkeypatch):
    s = _stomach(monkeypatch)
    called = []
    monkeypatch.setattr(s, "_on_digest_knowledge",
                        lambda p: called.append(p) or {"status": "ok"})
    out = s.on_pulse({"event_type": KnowledgeEvent.RAW,
                      "payload": {"trigger_reason": "contradiction_detection",
                                  "content": "知识矛盾: a vs b"}})
    assert out == {"status": "skipped",
                   "reason": "contradiction_payload_not_stored"}
    assert called == []


def test_normal_raw_proceeds(monkeypatch):
    s = _stomach(monkeypatch)
    called = []
    monkeypatch.setattr(s, "_on_digest_knowledge",
                        lambda p: called.append(p) or {"status": "ok"})
    out = s.on_pulse({"event_type": KnowledgeEvent.RAW,
                      "payload": {"trigger_reason": "file_digest", "content": "正文"}})
    assert out == {"status": "ok"}
    assert len(called) == 1
    assert called[0]["content"] == "正文"
    assert called[0]["trigger_reason"] == "file_digest"
