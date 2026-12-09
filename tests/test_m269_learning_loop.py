# -*- coding: utf-8 -*-
"""★493.269：human_read / 缺口记账 / 应答经验 最小单测。"""
from __future__ import annotations

from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus.knowledge.human_read import is_internal_value, make_human_read


def test_human_read_shape():
    for v in ("[器官职责说明书·自动生成] SafeEvolutionExecutor是框架中",
              "data/monitor/event_ledger（按天滚动）",
              "class PulseCortex: 负责意图路由",
              "【种子记忆】深度探索"):
        assert is_internal_value(v) and make_human_read(v) is None
    for v in ("技术架构是系统各部分的组合方式。",
              "注释是写给读代码的人看的说明。"):
        assert not is_internal_value(v) and make_human_read(v)


class _Pool:
    def __init__(self):
        self.nodes = []

    def add(self, node):
        self.nodes.append(node)
        return node.node_id

    def query(self, evol_level=None, space_path_prefix=None, limit=100, **k):
        out = []
        for n in self.nodes:
            if evol_level and n.evol_level != evol_level:
                continue
            if space_path_prefix and not str(n.space_path).startswith(space_path_prefix):
                continue
            out.append(n)
        return out[:limit]


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.node_pool = _Pool()
    iw._log = lambda *a, **k: None
    return iw


def test_gap_dedupe_and_experience():
    iw = _iw()
    g1 = iw._m269_record_gap("测试缺口问题", "no_answer")
    g2 = iw._m269_record_gap("测试缺口问题", "no_answer")
    assert g1 and g1 == g2
    assert sum(1 for n in iw.node_pool.nodes
               if n.space_path == "/学习缺口") == 1
    eid = iw._m269_write_experience("测试经验问题", "这是答案摘要内容", ["测试", "经验"],
                                    method="contemplation")
    assert eid
    iw._m269_write_experience("测试经验问题", "这是答案摘要内容", ["测试", "经验"],
                              method="contemplation")
    iw._m269_write_experience("测试经验问题", "这是答案摘要内容", ["测试", "经验"],
                              method="contemplation")
    hit = iw._m269_lookup_experience("测试经验内容")
    assert hit and "这是答案摘要内容" in hit
