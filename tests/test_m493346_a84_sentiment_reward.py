# -*- coding: utf-8 -*-
import time
from organs.core.PulseMotivationCycle import PulseMotivationCycle


class _Pool:
    def __init__(self): self.rows = []
    def record_experience(self, **kw): self.rows.append(kw)


def _call(question, answer="答", conf=0.9, method="rule"):
    o = PulseMotivationCycle.__new__(PulseMotivationCycle)
    o.experience_pool = _Pool()
    o._last_inference_record_time = 0.0
    o._inference_record_cooldown = 0
    o._log = lambda *a, **k: None
    r = o._on_inference_result({"question": question, "answer": answer,
                                "method": method, "confidence": conf,
                                "user_name": "小林"})
    return r, o.experience_pool.rows[-1]


def test_negative_low_reward_no_satisfied():
    r, row = _call("你这答复不相关，重来")
    assert r["reward"] < 0.6 and "满足" not in row["emotion_tags"]


def test_positive_high_reward():
    r, row = _call("谢谢你，说得很清楚")
    assert r["reward"] >= 0.8


def test_neutral_range():
    r, row = _call("胃怎么消化", conf=1.0)
    assert 0.5 <= r["reward"] <= 0.7


def test_two_dims_recorded():
    r, row = _call("谢谢")
    assert "task_confidence=" in row["content"] and "user_sentiment=" in row["content"]
    assert r["user_sentiment_source"] == "rule"


def test_task_confidence_preserved():
    r, _ = _call("谢谢", conf=1.0)
    assert r["task_confidence"] == 1.0


def test_negative_reward_value():
    r, _ = _call("你这答复不相关，重来")
    assert r["reward"] <= 0.5
