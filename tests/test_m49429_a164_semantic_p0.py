# -*- coding: utf-8 -*-
"""★493.429 A164 语义 P0 止损三刀（直答守卫 / 关键词整词 / 意图映射 26/26）。

全部真实调用目标方法；开关默认关，测试用 monkeypatch 开启后验证，不写生产 data。
"""
from __future__ import annotations

import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import LogLevel
from nucleus.qica.IntentChannels import ALL_INTENTS


class _PathPool:
    def __init__(self, dist):
        self._dist = dict(dist or {})

    def get_path_distribution(self):
        return dict(self._dist)


def _qica_for_paths(dist=None):
    from nucleus.qica.QICA import QICA
    q = QICA.__new__(QICA)
    q._knowledge_tree = object()
    q._domain_knowledge = {}
    q._node_pool = _PathPool(dist or {
        "/知识/天气": 20, "/地理/郑州": 10, "/知识": 5, "/自我": 2,
    })
    q.logs = []
    q._log = lambda lv, msg, *a, **k: q.logs.append((lv, str(msg)))
    return q


def _iw_for_direct():
    from organs.brain.PulseInnerWorld import PulseInnerWorld
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = object()
    iw.logs = []
    iw._log = lambda lv, msg, *a, **k: iw.logs.append((lv, str(msg)))
    return iw


def test_t01_direct_guard_blocks_time_answer_for_action_query():
    _orig_sw = config.ENABLE_M49429_DIRECT_GUARD
    iw = _iw_for_direct()
    q_action = "郑州今天天气怎么样，帮我搜索一下"
    try:
        # 开关关：旧行为逐字保持（见“今天”即回当前时间）
        config.ENABLE_M49429_DIRECT_GUARD = False
        old = iw._contemplative_reason(q_action, direct_only=True)
        assert old and "现在是" in old, old
        # 开关开：目标动作问句不再被时间直答抢答
        config.ENABLE_M49429_DIRECT_GUARD = True
        for q in (q_action, "帮我搜索郑州天气", "郑州今天的天气怎么样",
                  "帮我查一下明天北京的天气", "请打开今天的热搜新闻"):
            r = iw._contemplative_reason(q, direct_only=True)
            assert r is None or "现在是" not in r, (q, r)
        # 纯时间问句不得误伤
        for q in ("今天几号", "现在几点", "今年是哪年", "今天星期几"):
            r = iw._contemplative_reason(q, direct_only=True)
            assert r and "现在是" in r and "星期" in r, (q, r)
        assert any("[A164][49429]" in m for _lv, m in iw.logs), iw.logs
    finally:
        config.ENABLE_M49429_DIRECT_GUARD = _orig_sw


def test_t02_qica_path_segment_v2_keeps_whole_words():
    _orig_sw = config.QICA_PATH_SEGMENT_V2
    q = _qica_for_paths()
    raw = "帮我搜索郑州今天的天气"
    try:
        # 开关关：旧正则切片（2-6 连续汉字）
        config.QICA_PATH_SEGMENT_V2 = False
        q._resolve_knowledge_paths("搜索获取", ["/知识"], raw_input=raw)
        _old_log = [m for _lv, m in q.logs if "QICA语义路径: 输入关键词=" in m]
        assert _old_log, q.logs
        # 开启 V2：搜索/天气/郑州/今天完整词进入 _input_words 并记录
        config.QICA_PATH_SEGMENT_V2 = True
        q2 = _qica_for_paths()
        top = q2._resolve_knowledge_paths("搜索获取", ["/知识"], raw_input=raw)
        _v2_log = [m for _lv, m in q2.logs if "QICA语义路径: 输入关键词=" in m]
        assert _v2_log, q2.logs
        _line = _v2_log[-1]
        for _w in ("搜索", "天气", "郑州", "今天"):
            assert f"'{_w}'" in _line, _line
        assert top and "/知识/天气" in top, top
        # jieba 把“今天天气”并词时也补拆出 今天/天气
        q3 = _qica_for_paths()
        _w3 = q3._m49429_words_v2("郑州今天天气怎么样，帮我搜索一下")
        for _w in ("搜索", "天气", "郑州", "今天"):
            assert _w in _w3, _w3
    finally:
        config.QICA_PATH_SEGMENT_V2 = _orig_sw


def test_t03_qica_path_segment_v2_offline_replay_12_questions(tmp_path):
    _qs = (
        "帮我搜索郑州今天的天气",
        "郑州今天天气怎么样，帮我搜索一下",
        "查一下明天北京的天气",
        "今天几号",
        "现在几点",
        "今年是哪一年",
        "明天星期几",
        "什么是量子纠缠",
        "脉冲神经网络架构是什么",
        "技术架构如何划分模块",
        "搜索获取是什么意思",
        "记忆回想机制怎么工作",
    )
    _orig_sw_replay = config.QICA_PATH_SEGMENT_V2
    config.QICA_PATH_SEGMENT_V2 = True
    try:
        q = _qica_for_paths()
        rows = []
        for _q in _qs:
            q.logs.clear()
            out = q._resolve_knowledge_paths("知识查询", ["/知识"], raw_input=_q)
            assert isinstance(out, list) and out, (_q, out)
            words_line = [m for _lv, m in q.logs if "QICA语义路径: 输入关键词=" in m]
            assert words_line, (_q, q.logs)
            rows.append({"q": _q, "top": out[:3], "words_log": words_line[-1]})
        assert len(rows) == 12
        # 时间/天气句整词保留证据
        assert any("'搜索'" in r["words_log"] and "'天气'" in r["words_log"]
                   and "'郑州'" in r["words_log"] and "'今天'" in r["words_log"]
                   for r in rows), rows
        # tmp 落盘回放记录（不碰生产 data）
        import json
        (tmp_path / "replay_493429.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        config.QICA_PATH_SEGMENT_V2 = _orig_sw_replay


def test_t04_cortex_intent_map_26_of_26_and_unmapped_explicit_wont(monkeypatch):
    from organs.brain.PulseCortex import PulseCortex
    pc = PulseCortex.__new__(PulseCortex)
    v2map = PulseCortex._CORTEX_INTENT_STRATEGY_DEFAULT_V2
    oldmap = PulseCortex._CORTEX_INTENT_STRATEGY_DEFAULT
    # 26/26 覆盖
    assert set(ALL_INTENTS) == set(v2map), (set(ALL_INTENTS) - set(v2map),
                                             set(v2map) - set(ALL_INTENTS))
    assert len(v2map) == 26
    # 旧 16 类逐字不变
    for _k, _v in oldmap.items():
        assert v2map[_k] == _v, (_k, v2map[_k], _v)
    # 开启 V2
    monkeypatch.setattr(config, "ENABLE_M49429_CORTEX_INTENT_MAP_V2", True, raising=False)
    monkeypatch.setattr(config, "CORTEX_INTENT_MAP_V2", True, raising=False)
    expected = {
        "搜索获取": ("搜索/浏览器", "搜索/浏览器"),
        "任务执行": ("控制器", "控制器"),
        "时间日程": ("时间直答", "时间直答"),
        "自我查询": ("自我报告", "自我报告"),
    }
    for _it, (_cat, _name) in expected.items():
        r = pc._cort_select_intent_strategy(_it)
        assert r["category"] == _cat and r["name"] == _name, (_it, r)
    for _it in ALL_INTENTS:
        r = pc._cort_select_intent_strategy(_it)
        assert r["category"] != "不会", (_it, r)
        if _it not in oldmap:
            assert r["category"] != "rule_reason", (_it, r)
        else:
            assert r["category"] == oldmap[_it], (_it, r)
    # 未映射意图显式“不会”，禁止默认落 rule_reason
    r_unk = pc._cort_select_intent_strategy("未登记的意图XYZ")
    assert r_unk == {"category": "不会", "name": "不会"}, r_unk
    # 覆盖机制保留
    monkeypatch.setattr(config, "CORTEX_INTENT_STRATEGY_MAP", {"搜索获取": "custom_override"},
                        raising=False)
    r_ov = pc._cort_select_intent_strategy("搜索获取")
    assert r_ov["category"] == "custom_override", r_ov
    # 开关关：逐字回旧行为（未映射默认 rule_reason）
    monkeypatch.setattr(config, "ENABLE_M49429_CORTEX_INTENT_MAP_V2", False, raising=False)
    monkeypatch.setattr(config, "CORTEX_INTENT_MAP_V2", False, raising=False)
    monkeypatch.setattr(config, "CORTEX_INTENT_STRATEGY_MAP", {}, raising=False)
    assert pc._cort_select_intent_strategy("未登记的意图XYZ")["category"] == "rule_reason"
    assert pc._cort_select_intent_strategy("搜索获取")["category"] == "rule_reason"


def test_t05_a164_switches_boolean():
    assert isinstance(config.ENABLE_M49429_DIRECT_GUARD, bool)
    assert isinstance(config.QICA_PATH_SEGMENT_V2, bool)
    assert isinstance(config.ENABLE_M49429_CORTEX_INTENT_MAP_V2, bool)
    assert isinstance(config.CORTEX_INTENT_MAP_V2, bool)
