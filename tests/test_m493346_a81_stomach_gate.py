# -*- coding: utf-8 -*-
from nucleus.knowledge.ingest_gate import should_ingest
from organs.body.PulseStomach import PulseStomach


def _stomach():
    o = PulseStomach.__new__(PulseStomach)
    o._log = lambda *a, **k: None
    return o


def test_q1_compound():
    ok, why = should_ingest("曈曈 你最近怎么样？ 能感觉到自己的运行轨迹吗？")
    assert ok is False and why == "Q1"


def test_q1_rhetorical():
    assert should_ingest("你的运行逻辑 你能感受到吗？")[1] == "Q1"


def test_assistant_source():
    assert should_ingest("我一直在，随时可以聊～你呢？", source="assistant")[1] == "SRC"


def test_statement_ingests():
    assert should_ingest("胃通过胃酸和蠕动消化食物。")[0] is True


def test_explicit_memory():
    assert should_ingest("请记住我女儿叫小雨") == (True, "EXPLICIT")


def test_why_question_q2():
    assert should_ingest("为什么天是蓝的")[1] == "Q2"


def test_stomach_entry_rejects_question():
    r = _stomach()._do_digest("曈曈 你最近怎么样？", "x", "", "", {}, source="user")
    assert r["status"] == "rejected" and r["reason"] == "Q1"
