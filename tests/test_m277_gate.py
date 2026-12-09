# -*- coding: utf-8 -*-
"""★493.277：肝吸收三内容门 / 编号标题剥 / 残句连接词清理。"""
from __future__ import annotations

from organs.body.PulseLiver import PulseLiver
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _liver():
    class _Kal:
        def __init__(self):
            self.nodes = []

        def add_node(self, n):
            self.nodes.append(n)

    lv = PulseLiver.__new__(PulseLiver)
    lv.organ_name = "肝"
    lv._log = lambda *a, **k: None
    lv.node_pool = object()
    lv._kal = _Kal()
    lv._m380_digest_seen = lambda *a, **k: False
    return lv


def test_d1_content_gate():
    lv = _liver()
    cases = [
        ("你记得我吗", False),
        ("[二十三、人体UI与脉冲追踪经验（2026年6月17日新增）]", False),
        ("我了解到，[二十三、人体UI与脉冲追踪经验]", False),
        ("脉冲是节律信号，用来切分对话", True),
        ("你问的这个问题，我理解为是在关心记忆能力", True),
        ("PulseNode 是知识节点的数据结构", True),
    ]
    for text, should_add in cases:
        before = len(lv._kal.nodes)
        lv._on_digest_knowledge({"content": text, "source_organ": "代码学习"})
        added = len(lv._kal.nodes) > before
        assert added is should_add, (text, added, should_add)


def test_e1_question_default_reject():
    lv = _liver()
    for text in ("脉冲是什么", "你是曈曈吗", "你记得我吗", "明天会下雨吗"):
        before = len(lv._kal.nodes)
        lv._on_digest_knowledge({"content": text, "source_organ": "代码学习"})
        assert len(lv._kal.nodes) == before, text


def test_e1_statement_whitelist():
    lv = _liver()
    for text in ("脉冲是节律信号，用来切分对话",
                 "PulseNode 是知识节点的数据结构",
                 "这个模块是由三层池组成的"):
        before = len(lv._kal.nodes)
        lv._on_digest_knowledge({"content": text, "source_organ": "代码学习"})
        assert len(lv._kal.nodes) == before + 1, text


def test_e2_short_answer_kept():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    out = iw._m271_rewrite_external("我没有情感，但我会记住你。脉冲是节律信号。")
    assert "脉冲是节律信号" in out
    assert "这段我记不住" not in out


def test_e2_empty_fallback():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    assert iw._m271_rewrite_external("我没有情感。") == "这段我记不住，等我学到再说。"


def test_d2_numbered_title_stripped():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    out = iw._sanitize_internal_content(
        "我了解到，[二十三、人体UI与脉冲追踪经验（2026年6月17日新增）]", "脉冲是什么")
    assert "二十三" not in out and "人体UI" not in out
    normal = iw._sanitize_internal_content("脉冲是节律信号，用来切分对话", "q")
    assert normal.strip() == "脉冲是节律信号，用来切分对话"


def test_d3_orphan_connective_removed():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    raw = ("作为曈曈，我没有个人记忆功能来存储与特定个体的互动历史。"
           "因此，记得你。不过，我可以帮助你进行新的对话。")
    out = iw._m271_rewrite_external(raw)
    assert "因此" not in out and "记得你" not in out
    assert not out.startswith(("因此", "所以", "不过", "但"))
