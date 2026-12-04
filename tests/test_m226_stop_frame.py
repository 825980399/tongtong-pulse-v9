# -*- coding: utf-8 -*-
"""★493.226：记账列落盘 + 组键折叠 + L2 去模板 + 224 首轮/首调用时序。"""
import inspect
import json
import os
import types

import pyarrow as pa
import pyarrow.parquet as pq

import config
from nucleus.mnemosyne.PulseNode import PulseNode
from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot
from organs.body.PulseKidney import PulseKidney
from organs.body.PulseLiver import PulseLiver


def test_1_node_roundtrip_source_count():
    n = PulseNode(value="v", keywords=["k"], evol_level="L2")
    n.source_count = 148
    n.template_version = "v2"
    d = n.to_dict()
    assert d["source_count"] == 148 and d["template_version"] == "v2"
    n2 = PulseNode.from_dict(d)
    assert n2.source_count == 148 and n2.template_version == "v2"


def test_2_old_dict_defaults():
    d = {"value": "v", "keywords": [], "evol_level": "L1"}
    n = PulseNode.from_dict(d)
    assert n.source_count == 0 and n.template_version == ""


def test_3_write_row_has_columns():
    src = inspect.getsource(PulseSnapshot._nodes_to_parquet_columns)
    assert '"source_count"' in src and '"template_version"' in src


def test_4_old_parquet_read_defaults(tmp_path):
    p = str(tmp_path / "old.parquet")
    pq.write_table(pa.table({"node_id": ["node:o"], "value": ["v"]}), p)
    row = pq.read_table(p).to_pylist()[0]
    s = PulseSnapshot.__new__(PulseSnapshot)
    d = s._parquet_row_to_dict(row)
    assert d["source_count"] == 0 and d["template_version"] == ""


def test_5_group_fold_double_code():
    pl = PulseLiver.__new__(PulseLiver)
    pl._log = lambda *a, **k: None
    assert pl._m226_fold_segments("/自我理解/代码/代码") == "/自我理解/代码"


def test_6_group_fold_normal():
    pl = PulseLiver.__new__(PulseLiver)
    pl._log = lambda *a, **k: None
    assert pl._m226_fold_segments("/自我理解/代码/PulseHeart") == "/自我理解/代码/PulseHeart"


def test_7_l2_fallback_no_template(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_LIVER_SEMANTIC_SUMMARY", False)
    pl = PulseLiver.__new__(PulseLiver)
    pl._log = lambda *a, **k: None
    out = pl._build_l2_summary(["这是一段超过三十个字符的正文内容用于测试回退分支是否去模板"],
                               [1, 2, 3], "路径", "kw")
    assert "由" not in out and "条相关知识归纳" not in out


def test_8_first_retrain_no_command(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    k = PulseKidney.__new__(PulseKidney)
    k._log = lambda *a, **k: None
    monkeypatch.setattr("threading.Thread",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应起线程")))
    k._m224_maybe_retrain()
    assert k._m224_last_full_ts > 0
    assert not getattr(k, "_m224_new_samples", 0)


def test_9_banner_once(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_P0_QUALITY_DISCRIMINATOR", True)
    monkeypatch.setattr(config, "P0_DISCRIMINATOR_MODE", "offline_eval")
    k = PulseKidney.__new__(PulseKidney)
    k.LOGS = []
    k._log = lambda lv, msg, *a: k.LOGS.append(str(msg))
    k._m224_maybe_retrain = lambda: None
    k._m224_shadow_pass([], [])
    k._m224_shadow_pass([], [])
    assert sum(1 for m in k.LOGS if "[493.224E]" in m) == 1, k.LOGS
