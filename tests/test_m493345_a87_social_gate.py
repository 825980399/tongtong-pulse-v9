# -*- coding: utf-8 -*-
import os, tempfile
import nucleus.self_index.fastpath as fp


def test_composite_meta_skips_fastpath():
    assert fp.fastpath_should_skip("曈曈 你最近怎么样？ 能感觉到自己的运行轨迹吗？") is True
    assert fp.fastpath_should_skip("你的运行逻辑 你能感受到吗？") is True


def test_true_greetings_pass():
    for q in ("你好", "在吗", "曈曈，晚上好～", "最近感觉怎么样"):
        assert fp.fastpath_should_skip(q) is False, q


def test_greeting_explain_social():
    fp._SHADOW_PATH_OVERRIDE = os.path.join(tempfile.mkdtemp(), "s.jsonl")
    assert fp.self_query_fastpath_explain("你好")["action_id"] == "social.greeting"
    assert fp.self_query_fastpath_explain("曈曈，晚上好～")["confidence"] == 0.95


def test_composite_not_social_and_why_not():
    fp._SHADOW_PATH_OVERRIDE = os.path.join(tempfile.mkdtemp(), "s2.jsonl")
    assert fp.self_query_fastpath_explain("曈曈 你最近怎么样？ 能感觉到自己的运行轨迹吗？")["action_id"] != "social.greeting"
    assert fp.self_query_fastpath_explain("你最近怎么样？为什么你的答复总是不相关？")["action_id"] != "social.greeting"


def test_length_boundary_12_ok_13_no():
    assert fp._m345_social_body("最近感觉怎么样呀呀呀呀呀") is not None
    assert fp._m345_social_body("最近感觉怎么样呀呀呀呀呀呀") is None
