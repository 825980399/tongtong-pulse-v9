# -*- coding: utf-8 -*-
import json
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as P
import organs.brain.PulseSemanticComprehension as mod


def _reset():
    mod._M348_WIN.clear()


def test_constant_three_times_blocks():
    _reset()
    enum = ["元认知报告", "知识查询"]
    r1 = P._m337_override_allowed("一般对话", 0.2, "元认知报告", 0.80, enum)
    r2 = P._m337_override_allowed("一般对话", 0.2, "元认知报告", 0.80, enum)
    r3 = P._m337_override_allowed("一般对话", 0.2, "元认知报告", 0.80, enum)
    assert (r1[0], r2[0], r3[0]) == (True, True, False)
    assert r3[1] == "llm_constant"


def test_changed_intent_resets_run():
    _reset(); enum = ["元认知报告", "知识查询"]
    P._m337_override_allowed("一般对话", 0.2, "元认知报告", 0.80, enum)
    P._m337_override_allowed("一般对话", 0.2, "知识查询", 0.60, enum)
    r = P._m337_override_allowed("一般对话", 0.2, "元认知报告", 0.80, enum)
    assert r[0] is True


def test_conf_changes_not_constant():
    _reset(); enum = ["元认知报告"]
    for c in (0.80, 0.90, 0.70):
        r = P._m337_override_allowed("一般对话", 0.1, "元认知报告", c, enum)
        assert r[0] is True


def test_generated_hierarchy_26():
    with open("data/qica/intent_hierarchy.json", encoding="utf-8") as f:
        d = json.load(f)
    assert d["intent_count"] == 26 and len(d["intent_to_l1"]) == 26
    assert d["intent_to_l1"]["自我查询"] == "自我认知类"
    assert d["intent_to_l1"]["子代理任务"] == "交互与执行类"
