# -*- coding: utf-8 -*-
"""493.458 N1：元认知执行器自述门槛 + 最小常识事实表（水/冰相变）。"""
from __future__ import annotations

import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.local_common_facts import lookup
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Ctx:
    def __init__(self, q):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = "cid-n1"
        self.payload = {"strategy_context": {}}
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


def _mk_report_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._generate_self_awareness_snapshot = lambda: {
        "identity": {"name": "畈畈", "version": "v9.5", "organ_count": 71},
        "knowledge": {"total_nodes": 10},
    }
    return iw


def _mk_assemble_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._inference_count = 0
    iw._cache_inference = lambda *a, **k: None
    iw._enhance_answer = lambda answer, question=None, **k: answer
    iw._is_answerable_value = lambda v: True
    iw._identity_lookup = lambda q: ""
    iw._knowledge_retrieve = lambda q: None
    iw.node_pool = None
    iw._m49453_id_on = False
    return iw


def test_t01_commonsense_facts_table_positives_and_unknown():
    outs = {
        "水在标准大气压下多少度沸腾？": ("100", "℃", "摄氏度"),
        "标准大气压下水的沸点是多少？": ("100", "℃", "摄氏度"),
        "冰在标准大气压下多少度融化？": ("0", "℃", "摄氏度"),
    }
    for q, tokens in outs.items():
        r = lookup(q)
        assert r and r.get("answer"), q
        ans = str(r["answer"])
        for tok in tokens:
            assert tok in ans, (q, tok, ans)
        for bad in ("identity:", "organ_count", "元认知", "total_nodes"):
            assert bad not in ans, (q, bad)
    assert lookup("光速是多少？") is None
    assert lookup("水在月球上多少度沸腾？") is None
    assert lookup("") is None


def test_t02_execute_meta_gate_non_self_returns_none_and_self_external_ok():
    iw = _mk_report_iw()
    assert iw._execute_meta_cognitive_report("水在标准大气压下多少度沸腾？") is None
    assert iw._execute_meta_cognitive_report("光速是多少？") is None
    assert iw._execute_meta_cognitive_report("今天几号？") is None
    self_ans = iw._execute_meta_cognitive_report("你的运行状态怎么样？")
    assert self_ans and "我是畈畈" in self_ans and "71" in self_ans, self_ans
    for _bad in ("identity:", "knowledge:", "health:", "name=", "total_nodes="):
        assert _bad not in self_ans, (self_ans, _bad)
    health_ans = iw._execute_meta_cognitive_report("你的健康状态怎么样？")
    assert health_ans and "我是畈畈" in health_ans, health_ans
    ext = iw._execute_meta_cognitive_report("我们公司的运行报告怎么样？")
    assert ext == "这个问题我暂时没有可靠的知识可以回答，我不想编一个给你。", ext
    assert "identity:" not in str(ext)


def test_t03_assemble_knowledge_local_common_facts_three_cases_and_unknown():
    for q, expected, bad_marker in (
        ("水在标准大气压下多少度沸腾？", "100", "identity:"),
        ("标准大气压下水的沸点是多少？", "100", "organ_count"),
        ("冰在标准大气压下多少度融化？", "0", "元认知"),
    ):
        iw = _mk_assemble_iw()
        r = iw._ir_assemble_knowledge_answer(_Ctx(q))
        assert r and r["status"] == "local_common_fact", (q, r)
        ans = str(r["answer"])
        assert expected in ans and ("℃" in ans or "摄氏度" in ans), (q, ans)
        assert bad_marker not in ans, (q, ans)
    iw2 = _mk_assemble_iw()
    assert iw2._ir_assemble_knowledge_answer(_Ctx("光速是多少？")) is None
