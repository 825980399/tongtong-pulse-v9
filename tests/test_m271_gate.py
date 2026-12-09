# -*- coding: utf-8 -*-
"""★493.271 A2 自检 / A4 外脑改写 单测。"""
from __future__ import annotations

from organs.brain.PulseInnerWorld import PulseInnerWorld


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    return iw


def test_self_check_rejects_bad_answers():
    iw = _iw()
    assert iw._m271_self_check("技术架构是什么", "太短")["verdict"] == "reject"          # S1
    assert iw._m271_self_check("技术架构是什么", "技术架构是系统的组合方式或，")["verdict"] == "reject"  # S2
    assert iw._m271_self_check("技术架构是什么", "[静默·心声] 技术架构是系统的组合方式。")["verdict"] == "reject"  # S4
    assert iw._m271_self_check("技术架构是什么", "技术架构是系统的组合方式。")["verdict"] == "adopt"


def test_self_check_weak_match():
    iw = _iw()
    r = iw._m271_self_check("技术架构是什么", "这是一个很长的回答，但完全没有覆盖问句里的实体词。")
    assert r["S1"] and r["S2"] and r["S4"]
    assert r["verdict"] == "weak_match"


def test_rewrite_identity_shell():
    iw = _iw()
    raw = "作为一个数字生命体，我没有个人记忆或情感。技术架构是系统的组合方式。"
    out = iw._m271_rewrite_external(raw)
    assert "作为一个数字生命体" not in out
    assert "我没有个人记忆" not in out
    assert "技术架构" in out


def test_rewrite_template_shell():
    iw = _iw()
    raw = "以下是关于技术架构的详细分析：首先，技术架构是系统组合方式。其次，它划清边界。最后，希望以上回答对你有帮助"
    out = iw._m271_rewrite_external(raw)
    assert "以下是" not in out and "首先" not in out and "最后" not in out
    assert "希望以上回答对你有帮助" not in out
    assert "技术架构" in out


class _Pool:
    def __init__(self):
        self.nodes = []

    def query(self, evol_level=None, limit=100, **k):
        return self.nodes[:limit]


def test_delegate_brief_three_sections():
    iw = _iw()
    iw.node_pool = _Pool()
    for i in range(3):
        n = type("N", (), {"value": f"技术架构是系统第{i}部分的组合方式"})()
        iw.node_pool.nodes.append(n)
    brief = iw._m271_build_delegate_brief(
        type("C", (), {"question": "你对技术架构了解多少"})())
    assert "问句原文" in brief and "我的初步理解" in brief and "我不确定的是" in brief
    assert len(brief) >= 80


def test_llm_unverified_excluded():
    iw = _iw()
    n1 = type("N", (), {"source": "llm_unverified"})()
    n2 = type("N", (), {"source": "self_verified"})()
    assert not iw._m271_node_allowed(n1)
    assert iw._m271_node_allowed(n2)


def test_rewrite_passes_self_check():
    iw = _iw()
    out = iw._m271_rewrite_external("作为一个数字生命体，我没有个人记忆。技术架构是系统各部分的组合方式。")
    r = iw._m271_self_check("技术架构是什么", out)
    assert r["S1"] and r["S2"] and r["S4"]
