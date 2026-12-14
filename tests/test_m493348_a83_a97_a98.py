# -*- coding: utf-8 -*-
import os
from organs.brain.PulseInnerWorld import PulseInnerWorld
from organs.core.PulseMotivationCycle import _m346_user_sentiment as sent
from nucleus.semantic.bridge_encoder import BridgeEncoder


def _iw(cap):
    o = PulseInnerWorld.__new__(PulseInnerWorld)
    o._sanitize_answer = lambda x: x
    o._m269b_strict = lambda: True
    o._m269_should_write_experience = lambda *a, **k: True
    o._m269_norm = lambda x: str(x)
    o._M269_EXP_PATH = "/tmp/exp"; o._M269_GENERIC = set(); o._m269_nodes = lambda p: []
    class P:
        def add(self, n): cap.append(n)
    o.node_pool = P()
    return o


def test_a83_real_write_all_kept():
    cap = []; o = _iw(cap)
    o._m269_write_experience("胃怎么消化", "胃消化通过胃酸与蠕动",
                             ["胃消化", "胃酸", "蠕动", "正常词"])
    assert cap[0].keywords == ["胃消化", "胃酸", "蠕动", "正常词"]


def test_a83_real_write_tech_kept():
    cap = []; o = _iw(cap)
    o._m269_write_experience("技术路线", "AI 智能与机器学习是两条不同的技术路线",
                             ["AI 智能", "机器学习"])
    assert cap[0].keywords == ["AI 智能", "机器学习"]


def test_a83_real_write_answer_fragment_dropped():
    cap = []; o = _iw(cap)
    o._m269_write_experience("q", "我明白了，这就处理", ["我明白了", "处理"])
    assert "我明白了" not in cap[0].keywords


def test_a97_negation_words():
    assert sent("不清楚")[0] <= 0.4
    assert sent("我说得不清楚")[0] <= 0.4
    assert sent("我不想继续了")[0] <= 0.4
    assert sent("不能继续")[0] <= 0.4
    assert sent("没有更好")[0] <= 0.4
    assert sent("清楚")[0] >= 0.8 and sent("继续")[0] >= 0.8
    assert sent("没问题")[0] >= 0.8


def test_a98_ready_no_proc_reconnects():
    o = BridgeEncoder.__new__(BridgeEncoder)
    o._ready = True; o._attached_pid = 0; o._proc = None
    o._restarts = 0; o._port = 0; o._state_reason = ""
    hit = []
    o._m346_attach = lambda: (hit.append("a") or False)
    o._spawn = lambda: (hit.append("s") or True)
    o._handshake_elapsed = 0.0; o._err_tail = lambda: ""
    assert o._ensure() is True and hit == ["a", "s"]
