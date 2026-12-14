# -*- coding: utf-8 -*-
"""493.344 验收补（星轨）：真调 `_rule_reason` 的用例。

存在理由：路灯 344 的 18 个用例只测了纯函数 `_m344_is_self_report_question`，
没有一条执行 `_rule_reason` 本体 ⇒ 刀1 插入 intent 早分支时删掉的
`q = question.strip().lower()` 未被发现，而函数体内有 14 处引用 q
⇒ 早分支一旦"放行"（或 intent 为空走正常链）就在 L303 抛
`NameError: name 'q' is not defined`，整条规则链被打断。

本文件是"真调层"守卫：任何把 q 再删掉、或在早分支里写 return None 的改动，
都会在这里红。
"""
from __future__ import annotations

import pytest

from organs.brain.pulse_inner_world_support import PulseInnerWorldSupportMixin


class _Stub(PulseInnerWorldSupportMixin):
    """只为 `_rule_reason` 提供最小依赖，避免拉起整个内在世界。"""

    def __init__(self):
        self.logs: list[str] = []
        self.template_hits = 0
        self.growth_hits = 0
        # `_build_growth_retrospective` 等下游分支会读这些属性
        self.node_pool = None
        self.info_field = None
        self.self_awareness = None

    def __getattr__(self, name):
        """本用例只关心 `_rule_reason` 能否跑到底（不抛 NameError: q），
        下游器官属性一律给 None（falsy）让它跳过，不在这里重复搭建整棵依赖树。
        """
        if name.startswith("__"):
            raise AttributeError(name)
        return None

    def _log(self, level, msg, *a, **kw):  # noqa: ANN001
        self.logs.append(str(msg))

    def _build_self_inspect_response(self, user_name, guidance=None, question=""):  # noqa: ANN001
        self.template_hits += 1
        return "作为我的创造者，我很愿意和你分享我的一切——"

    def _build_growth_retrospective(self, user_name, guidance=None):  # noqa: ANN001
        """L303 的 `_meta_phrases` 命中后走这里。
        钉住它即可证明"执行到了 L303"——也就是 `q` 确实可用（本文件的守卫目标）。
        """
        self.growth_hits += 1
        return "growth"

    def _is_question_sentence(self, q):  # noqa: ANN001
        return False


FEEDBACK = [
    "你能不能感受到自己的变化？",
    "你的整体协作性，你有没有感觉哪里不对的？",
    "那你自己审视自身看看自己哪里存在问题",
    "你的自身回答出现问题与回复不相关的情况",
    "你的三轮递进式的深度思考存在问题，你进行自视",
    "还有你的委派也存在问题，你进行自视",
]


@pytest.mark.parametrize("q", FEEDBACK)
def test_feedback_must_not_use_template(q):
    """小林原话：必须放行，且不得调用自我介绍模板。"""
    s = _Stub()
    s._rule_reason(q, "小林", {"composite_closeness": 0.98}, intent="元认知报告")
    assert s.template_hits == 0, f"反馈类问题仍走了自我介绍模板: {q}"
    assert any("放行继续正常链" in m for m in s.logs), "缺少放行日志"


@pytest.mark.parametrize("q", ["你是谁", "你有哪些器官", "你的架构是怎么构成的"])
def test_self_report_must_use_template(q):
    s = _Stub()
    s._rule_reason(q, "小林", {"composite_closeness": 0.98}, intent="元认知报告")
    assert s.template_hits == 1, f"自述类问题未走模板: {q}"


def test_rule_reason_survives_to_meta_block():
    """回归守卫：早分支放行后必须能执行到 L303 的 `_meta_phrases`，不许抛 NameError: q。"""
    s = _Stub()
    s._rule_reason("你最近学到了什么", "小林", None, intent="知识查询")
    assert s.growth_hits == 1, "未执行到 L303 的元问题拦截（q 可能未定义）"


def test_rule_reason_no_intent_also_survives():
    """intent 为空（老调用方）也必须能走到 L303 —— 这才是真实对话的主路径。"""
    s = _Stub()
    s._rule_reason("你最近学到了什么", "小林", None)  # 不传 intent
    assert s.growth_hits == 1, "intent 为空时未执行到 L303"