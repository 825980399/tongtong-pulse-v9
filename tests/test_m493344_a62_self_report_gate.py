# -*- coding: utf-8 -*-
from organs.brain.pulse_inner_world_support import _m344_is_self_report_question as f

NEG = ["你能不能感受到自己的变化？",
       "你的整体协作性，你有没有感觉哪里不对的？",
       "那你自己审视自身看看自己哪里存在问题",
       "你的自身回答出现问题与回复不相关的情况",
       "你的三轮递进式的深度思考存在问题，你进行自视",
       "还有你的委派也存在问题，你进行自视"]
POS = ["你是谁", "你有哪些器官", "你的架构是怎么构成的", "你的知识体系是怎么样运转的"]


def test_negative_feedback_all_false():
    assert [q for q in NEG if f(q)] == []


def test_positive_self_all_true():
    assert [q for q in POS if not f(q)] == []


def test_boundary_organ_true_and_why_false():
    assert f("你的胃是怎么消化的") is True
    assert f("你为什么老是答错") is False
