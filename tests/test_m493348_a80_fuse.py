# -*- coding: utf-8 -*-
import logging
import nucleus.qica.IntentChannels as ic


def test_low_margin_degrades():
    r = ic.fuse({"keyword": {"知识查询": 0.50}, "semantic": {"深度分析": 0.49}})
    assert r["margin"] < 0.05 and r["low_margin"] is True
    assert r["method"] == "knowledge_retrieve" and r["margin_thr_used"] == 0.05


def test_high_margin_not_degraded():
    r = ic.fuse({"keyword": {"知识查询": 0.80}, "semantic": {"深度分析": 0.20}})
    assert r["low_margin"] is False and r["margin"] >= 0.05
    assert r["method"] == "knowledge_retrieve"  # 与修前高 margin 同值


def test_single_channel_not_low():
    r = ic.fuse({"keyword": {"知识查询": 0.30}})
    assert r["low_margin"] is False


def test_l1_log_consumer(caplog):
    with caplog.at_level(logging.INFO):
        r = ic.fuse({"keyword": {"知识查询": 0.8}, "semantic": {"深度分析": 0.1}})
    assert r["l1_category"]
    assert any("[493.348][L1]" in x for x in caplog.text.splitlines())
