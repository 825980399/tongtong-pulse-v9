# -*- coding: utf-8 -*-
"""★493.263-c：元对话词表收窄 8 用例（4 函数覆盖）。"""
from organs.brain.pulse_inner_world_knowledge import PulseInnerWorldKnowledgeMixin


class _Self(PulseInnerWorldKnowledgeMixin):
    def __init__(self):
        self.node_pool = object()
        self._cached_life_state = {"energy": 80, "emotion": "平静", "focus": 0.7}
        self._log = lambda *a, **k: None


def test_meta_hits():
    s = _Self()
    assert "我没法自评" in (s._meta_dialog_answer("你的回复是不是有些不稳定") or "")
    assert "我没法自评" in (s._meta_dialog_answer("你是不是都很累") or "")


def test_knowledge_questions_skip_meta():
    s = _Self()
    for q in ("是不是所有代码都要有注释", "是不是向量重建过",
              "你对技术架构了解多少", "你觉得这段代码怎么样"):
        assert s._meta_dialog_answer(q) is None


def test_state_direct():
    s = _Self()
    ans = s._contemplative_reason("你最近感觉怎么样")
    assert "能量" in (ans or "")


def test_identity_direct():
    s = _Self()
    ans = s._contemplative_reason("曈曈 你是谁")
    assert "曈曈" in (ans or "") and "我叫" in (ans or "")
