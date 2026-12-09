# -*- coding: utf-8 -*-
"""★493.273 第三方 P0 三条：状态查询 / 归纳硬编码 / [internal] 剥标。"""
from __future__ import annotations

from nucleus.qica.QICA import QICA
from organs.brain.PulseInnerWorld import PulseInnerWorld


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    return iw


def test_a_status_query_maps_meta_report():
    q = QICA()
    assert q._intent_to_method["状态查询"]["method"] == "meta_cognitive_report"
    r = q.classify_internal({"content": "你最近运行得怎么样", "user_name": "测试"})
    assert r.get("suggested_method") == "meta_cognitive_report"


def test_b_inductive_no_hardcoded_conclusion():
    iw = _iw()
    q1 = ("一、今天北京下雨了，气温下降\n二、明日降雨概率 80%\n"
          "三、降雨量比上周多两成")
    q2 = ("一、灶台火焰偏黄，温度不够\n二、加柴后火焰变白\n"
          "三、火焰变小了，水温升高")
    o1 = iw._derive_inductive_from_samples(q1)
    o2 = iw._derive_inductive_from_samples(q2)
    assert o1 and o2 and o1 != o2
    for bad in ("认知突破", "自我确认", "正面情绪"):
        assert bad not in o1 and bad not in o2
    assert ("共性词：" in o1 or "我不敢替你下结论" in o1)
    assert ("共性词：" in o2 or "我不敢替你下结论" in o2)


def test_c_internal_strip_keep_body():
    iw = _iw()
    a = iw._sanitize_answer("[internal]关联知识：脉冲是节律信号，用来切分对话")
    assert a == "关联知识：脉冲是节律信号，用来切分对话"
    b = iw._sanitize_answer("[internal]def foo():\n    return 1")
    assert "def " not in b and "return" not in b
    c = iw._sanitize_internal_content("直接知识：脉冲是节律信号")
    assert c.strip() == "脉冲是节律信号"
    d = iw._sanitize_internal_content("技术架构分四层，感知层负责输入")
    assert "技术架构分四层" in d
    e = iw._sanitize_answer("[internal]关联知识：xxx。正常答案在后")
    assert e == "关联知识：xxx。正常答案在后"
