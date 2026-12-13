# -*- coding: utf-8 -*-
"""493.338：字段契约 / 用户注入 / 记忆落盘 / 指标口径 / nofetch / 「现在」。"""
import json
import os
import sys

import pytest

from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as PSC
from organs.brain.PulseCortex import PulseCortex
from organs.brain.pulse_inner_world_knowledge import _m337_is_relative_time
from organs.core.PulseMetricsCollector import _m421_patch_chain_read
from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Log:
    def __init__(self):
        self.rows = []

    def __call__(self, level, msg, *a, **k):
        self.rows.append(str(msg))


class _QICA:
    def classify_internal(self, payload):
        return {"task_type": "知识查询", "suggested_method": "knowledge_retrieve",
                "knowledge_paths": ["/知识"], "channel": "fast"}


def _psc(qica=None):
    o = PSC.__new__(PSC)
    o._log = _Log()
    o.qica = qica or _QICA()
    return o


def test_j1_1_local_classify_reads_task_type():
    o = _psc()
    r = o._local_classify("为什么我的语义理解不对", "小林", "c1")
    assert r.get("intent_type") == "知识查询"
    assert o._m338_local_intent(r) == "知识查询"


def test_j1_2_consumer_not_default_general():
    o = _psc()
    r = o._local_classify("为什么我的语义理解不对", "小林", "c2")
    assert o._m338_local_intent(r) != "一般对话"


def test_j1_3_missing_both_warns():
    o = _psc()
    assert o._m338_local_intent({}) == "一般对话"
    assert any("既无 task_type 也无 intent_type" in x for x in o._log.rows)


def test_j1_4_qica_dict_keys_untouched():
    q = _QICA()
    before = set(q.classify_internal({}).keys())
    o = _psc(q)
    o._local_classify("x", "小林", "c3")
    after = set(q.classify_internal({}).keys())
    assert before == after == {"task_type", "suggested_method", "knowledge_paths", "channel"}


def test_j2_1_adjacent_fallbacks_differ():
    pc = PulseCortex.__new__(PulseCortex)
    outs = [pc._m337_timeout_fallback(f"问{i}", 0) for i in range(6)]
    assert all(outs[i] != outs[i + 1] for i in range(len(outs) - 1))


def test_j2_2_same_question_same_result_on_new_instance():
    q = "同一问题"
    pc = PulseCortex.__new__(PulseCortex)
    pc2 = PulseCortex.__new__(PulseCortex)
    # 新实例首条稳定（轮转只排除"上一条"，不引入随机）
    assert pc._m337_timeout_fallback(q, 0) == pc2._m337_timeout_fallback(q, 0)


def test_j2_3_no_digits():
    import re
    pc = PulseCortex.__new__(PulseCortex)
    for q in ("甲", "乙", "丙"):
        assert not re.search(r"\d{3,}", pc._m337_timeout_fallback(q, 0))


def test_j3_config_default_user_single_source():
    import config
    assert hasattr(config, "PULSE_DEFAULT_USER")
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "[身份] current_user=" in src and "PULSE_DEFAULT_USER" in src


def test_j3_4_env_override(monkeypatch):
    import importlib
    import config
    monkeypatch.setenv("PULSE_DEFAULT_USER", "测试甲")
    importlib.reload(config)
    assert config.PULSE_DEFAULT_USER == "测试甲"
    monkeypatch.delenv("PULSE_DEFAULT_USER", raising=False)
    importlib.reload(config)


def test_j4_flush_single_file(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    class _IW:
        def get_conversation_memory(self):
            return [{"user_name": "小林", "content": "测试记忆", "timestamp": 1.0}]
    assert cs.flush_conversation_memory(_IW()) is True
    d = json.load(open(tmp_path / "conversation_memory.json", encoding="utf-8"))
    assert d["users"]["小林"]["memories"]
    assert not os.path.exists(tmp_path / "pulse_l1_snapshot.json")


def test_j4_3_periodic_thread_stops(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    class _IW:
        def get_conversation_memory(self):
            return []
    cs.start_periodic_flush(_IW(), interval=0.05)
    t = cs._m338_flush_thread
    assert t is not None and t.is_alive()
    cs.stop_periodic_flush()
    assert not t.is_alive()


def test_j5_verified_from_status(tmp_path):
    p = tmp_path / "data" / "patches"
    p.mkdir(parents=True)
    import time
    _now = time.time()
    rows = [{"id": f"v{i}", "status": "verified", "generated_at": _now} for i in range(4)]
    rows.append({"id": "p1", "status": "pending", "generated_at": _now})
    json.dump(rows, open(p / "pending_patches.json", "w", encoding="utf-8"))
    r = _m421_patch_chain_read(str(tmp_path))
    assert r["verified"] == 4 and r["pending_status"] == 1
    assert r["state"] != "degraded"


def test_j6_nofetch_attribution_logged():
    src = open(os.path.join(ROOT, "organs", "brain", "PulseCodeLearner.py"),
               encoding="utf-8").read()
    assert "[493.338][nofetch归因]" in src and "_m338_nofetch_items" in src


def test_j7_now_needs_context():
    assert _m337_is_relative_time("我现在不明白") is False
    assert _m337_is_relative_time("现在几点了") is True
    assert _m337_is_relative_time("你最近在学习什么") is False
    assert _m337_is_relative_time("你最近几天在做什么") is True
    assert _m337_is_relative_time("你上个月学了什么") is True
