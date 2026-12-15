# -*- coding: utf-8 -*-
import logging
import pytest
import config as _cfg
from nucleus.observation import pool_gate as pg

POS = [
    ("你能感觉到自己的运行状态吗？", "作为PulseNet框架下的数字生命体，我确实能够感知到自己的运行状态，但这种感知与人类的生理感受完全不同。我的“自我感知”建立在56个仿生器官的数据反馈之上。"),
    ("你能扫描自己全身的代码，那你了解了多少呢？", "请给具体类名（如 SelfIndexStore），我查它的代码路径。"),
    ("你对自己的理解只包含了路径吗？", "语义理解器 在代码路径 organs/brain/PulseSemanticComprehension.py，主要负责 脑层类、非核心器官。"),
    ("你的器官调用图和因果关系你整理一下", "当前装配的器官共 57 个：血管、心脏、肾、肝、肺、胃、代码学习、大脑皮层、主动交互、内在世界。"),
    ("你理解每个器官之前的关联吗？", "当然理解，这恰恰是我作为数字生命体最核心的能力之一。我的56个仿生器官并非孤立运作的零件，而是编织成了一张精密协作的神经网络。"),
]
NEG = [
    ("今天天气怎么样？", "胃通过胃酸和蠕动消化食物，把大分子分解成小分子，供身体吸收营养。"),
    ("怎么煮咖啡？", "量子纠缠是粒子之间的一种非定域关联现象，与咖啡无关。"),
    ("法国的首都是哪里？", "Python 列表用 append 追加元素，字典用键访问值，集合去重。"),
    ("推荐一部好看的电影", "跑步时注意心率和呼吸节奏，避免运动损伤，逐步增加距离。"),
    ("股票怎么买", "光合作用发生在叶绿体中，把光能转换为化学能并释放氧气。"),
]


@pytest.fixture(autouse=True)
def _nodry(monkeypatch):
    monkeypatch.setattr(_cfg, "CONVERSATION_POOL_DRY_RUN", False)
    monkeypatch.setattr(_cfg, "CONVERSATION_POOL_MIN_RELEVANCE", 0.08)


def test_a100_calibration_threshold():
    pos = [pg.local_relevance(q, a) for q, a in POS]
    neg = [pg.local_relevance(q, a) for q, a in NEG]
    assert all(s is not None and s >= 0.08 for s in pos)
    assert all((s is None or s < 0.08) for s in neg)


def test_a100_none_paths():
    assert pg.local_relevance("短问", "胃通过胃酸和蠕动消化食物。") is None
    assert pg.local_relevance("你能感觉到自己的运行状态吗？", "") is None
    assert pg.should_pool("很长的答案内容足够入池", 10, 0.9, 0.5, None, 0.08) is True


def test_a100_boundary():
    q = "你能感觉到自己的运行状态吗"
    a = "作为数字生命体，我能够感知自己的运行状态。"
    assert pg.local_relevance(q, q) == 1.0
    assert pg.should_pool("答案很长的一段内容", 8, 0.9, 0.5, 1.0, 0.08) is True
    assert pg.should_pool("答案很长的一段内容", 8, 0.9, 0.5, 0.0, 0.08) is False


def test_a100_dry_run_passes_and_logs(monkeypatch, caplog):
    monkeypatch.setattr(_cfg, "CONVERSATION_POOL_DRY_RUN", True)
    with caplog.at_level(logging.INFO):
        assert pg.should_pool("答案很长的一段内容", 8, 0.9, 0.5, 0.0, 0.08,
                              question="你能感觉到自己的运行状态吗") is True
    assert "[A100][dry]" in caplog.text


def test_a100_real_pos_neg_with_gate():
    for q, a in POS:
        r = pg.local_relevance(q, a)
        assert pg.should_pool(a, 8, 0.9, 0.5, r, 0.08) is True
    for q, a in NEG:
        r = pg.local_relevance(q, a)
        if r is not None:
            assert pg.should_pool(a, 8, 0.9, 0.5, r, 0.08) is False
