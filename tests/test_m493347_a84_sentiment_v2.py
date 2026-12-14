# -*- coding: utf-8 -*-
from organs.core.PulseMotivationCycle import _m346_user_sentiment as f

CASES = [
    ("不错", "pos"), ("这个方案不错，继续", "pos"), ("特别感谢", "pos"),
    ("谢谢，说得很清楚", "pos"), ("我明白了", "pos"),
    ("差不多可以了", "soft_pos"), ("别停，继续跑", "soft_pos"),
    ("我有一个问题想问你", "neutral"), ("这个问题怎么解决", "neutral"),
    ("别人也能用吗", "neutral"), ("差别在哪", "neutral"),
    ("时差没倒过来", "neutral"), ("请停止这个进程", "neutral"),
    ("这个功能有漏洞要修", "neutral"), ("胃怎么消化", "neutral"),
    ("不相关，重来", "neg"), ("听不懂", "neg"), ("你太让我失望了", "neg"),
]


def test_18_sentences_all_correct():
    bad = []
    for q, kind in CASES:
        s, src = f(q)
        ok = {"pos": s >= 0.8, "soft_pos": s >= 0.7,
              "neutral": 0.5 <= s <= 0.7, "neg": s <= 0.4}[kind]
        if not ok:
            bad.append((q, s, kind))
    assert bad == [] and len(CASES) == 18


def test_not_all_negative_or_positive():
    vals = [f(q)[0] for q, _k in CASES]
    assert any(v >= 0.8 for v in vals) and any(v <= 0.4 for v in vals)


def test_source_rule_v2():
    assert f("不错")[1] == "rule_v2"


def test_reverse_old_words(monkeypatch):
    # 执行级对照：346 旧词表把「不错」判 0.2；这里复现旧词表输入
    _t = "不错"
    _neg_old = ("错",)
    assert any(w in _t for w in _neg_old) is True
    assert f(_t)[0] >= 0.8
