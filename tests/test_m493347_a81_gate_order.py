# -*- coding: utf-8 -*-
from nucleus.knowledge.ingest_gate import should_ingest

ROWS = [
    ("我叫小林，今年 30 岁", True, "OK"),
    ("记住：我的生日是 5 月 3 日", True, "EXPLICIT"),
    ("你为什么没记住我刚才说的？", False, "Q1"),
    ("你还记得我刚才让你记住的那句话吗？", False, "Q1"),
    ("今天天气怎么样？", False, "Q1"),
    ("胃是怎么消化的？", False, "Q1"),
    ("我们讨论一下是否要改造", True, "OK"),
    ("帮我记住这个命令：taskkill /F /IM python.exe", True, "EXPLICIT"),
]


def test_eight_gate_rows():
    got = [(should_ingest(q)[0], should_ingest(q)[1]) for q, _o, _r in ROWS]
    assert got == [(o, r) for _q, o, r in ROWS]


def test_remember_question_rejected():
    assert should_ingest("你为什么没记住我刚才说的？") == (False, "Q1")


def test_statement_shihou_pass():
    assert should_ingest("我们讨论一下是否要改造") == (True, "OK")
