# -*- coding: utf-8 -*-
"""★493.271 A2 自检 / A4 外脑改写 单测。"""
from __future__ import annotations

from organs.brain.PulseInnerWorld import PulseInnerWorld


def _iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw._log = lambda *a, **k: None
    return iw


def test_self_check_rejects_bad_answers():
    iw = _iw()
    assert iw._m271_self_check("技术架构是什么", "太短")["verdict"] == "reject"          # S1
    assert iw._m271_self_check("技术架构是什么", "技术架构是系统的组合方式或，")["verdict"] == "reject"  # S2
    assert iw._m271_self_check("技术架构是什么", "[静默·心声] 技术架构是系统的组合方式。")["verdict"] == "reject"  # S4
    assert iw._m271_self_check("技术架构是什么", "技术架构是系统的组合方式。")["verdict"] == "adopt"


def test_self_check_weak_match():
    iw = _iw()
    r = iw._m271_self_check("技术架构是什么", "这是一个很长的回答，但完全没有覆盖问句里的实体词。")
    assert r["S1"] and r["S2"] and r["S4"]
    assert r["verdict"] == "weak_match"


def test_rewrite_identity_shell():
    iw = _iw()
    raw = "作为一个数字生命体，我没有个人记忆或情感。技术架构是系统的组合方式。"
    out = iw._m271_rewrite_external(raw)
    assert "作为一个数字生命体" not in out
    assert "我没有个人记忆" not in out
    assert "技术架构" in out


def test_rewrite_template_shell():
    iw = _iw()
    raw = "以下是关于技术架构的详细分析：首先，技术架构是系统组合方式。其次，它划清边界。最后，希望以上回答对你有帮助"
    out = iw._m271_rewrite_external(raw)
    assert "以下是" not in out and "首先" not in out and "最后" not in out
    assert "希望以上回答对你有帮助" not in out
    assert "技术架构" in out


class _Pool:
    def __init__(self):
        self.nodes = []

    def query(self, evol_level=None, limit=100, **k):
        return self.nodes[:limit]


def test_delegate_brief_three_sections():
    iw = _iw()
    iw.node_pool = _Pool()
    for i in range(3):
        n = type("N", (), {"value": f"技术架构是系统第{i}部分的组合方式"})()
        iw.node_pool.nodes.append(n)
    brief = iw._m271_build_delegate_brief(
        type("C", (), {"question": "你对技术架构了解多少"})())
    assert "问句原文" in brief and "我的初步理解" in brief and "我不确定的是" in brief
    assert len(brief) >= 80


def test_llm_unverified_excluded():
    iw = _iw()
    n1 = type("N", (), {"source": "llm_unverified"})()
    n2 = type("N", (), {"source": "self_verified"})()
    assert not iw._m271_node_allowed(n1)
    assert iw._m271_node_allowed(n2)


def test_brief_quality_empty_shell():
    iw = _iw()
    for n in (13, 20, 25):
        b = (f"问句原文：{'问' * n}\n我的初步理解：我暂时没有找到直接相关的知识\n"
             f"我不确定的是：我不确定这个回答是否完整覆盖了你的问题")
        assert not iw._m271_brief_quality(b)
    real = ("问句原文：你对技术架构了解多少\n我的初步理解：" + "技术架构是系统各部分的组合方式与边界划分，" * 2 +
            "\n我不确定的是：我不确定是否覆盖全部细节")
    assert iw._m271_brief_quality(real)


def test_weak_suffix_wording():
    assert "我只查到" in PulseInnerWorld._M271_WEAK_SUFFIX
    assert "我不确定" in PulseInnerWorld._M271_WEAK_SUFFIX
    assert "是不是你问的" not in PulseInnerWorld._M271_WEAK_SUFFIX


def test_d3_structured_external_source():
    from organs.body.PulseLiver import PulseLiver
    cases = [
        ({"source_organ": "PulseLung"}, True), ({"source_organ": "肺"}, True),
        ({"source": "llm"}, True), ({"provider": "doubao"}, True),
        ({"source_organ": "self_model"}, False), ({"channel": "model_router"}, False),
        ({"source_organ": "代码学习", "source": "llm"}, False),
        ({"source_organ": "代码学习"}, False),
    ]
    for payload, expect in cases:
        assert PulseLiver._m272_is_external_source(payload) is expect, payload


def test_d1_sweep_once_and_throttle():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    out = []
    pm._emit = lambda event, payload=None, **k: out.append(payload)
    pm._m272_progress_cids = {"c1": 0.0}
    pm._m272_sweep_timeouts(now=100.0)
    assert len(out) == 1 and out[0]["source"] == "watchdog_progress" and out[0]["is_progress"]
    assert pm._m272_progress_cids == {}
    pm._m272_sweep_timeouts(now=101.0)
    assert len(out) == 1


def test_d2_answer_dedupe_window():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    assert not pm._m272_answer_dup("c1", now=100.0)
    assert pm._m272_answer_dup("c1", now=110.0)
    assert not pm._m272_answer_dup("c1", now=161.0)
    assert not pm._m272_answer_dup("c2", now=161.0)


def test_c2_speak_bypass_immediate_and_initiative_rejected():
    import time
    from organs.motor.PulseMouth import PulseMouth
    from nucleus.const import ChatEvent, MouthEvent
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    pm._on_speak = lambda payload: {"status": "replied"}
    pm._on_initiative = lambda payload: {"status": "initiative"}
    t0 = time.time()
    assert pm.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {}})["status"] == "replied"
    t1 = time.time()
    time.sleep(0.3)
    t2 = time.time()
    assert pm.on_pulse({"event_type": MouthEvent.SPEAK, "payload": {}})["status"] == "replied"
    t3 = time.time()
    assert t1 - t0 < 0.3 and t3 - t2 < 0.3
    pm._m49386_speak_active_until = time.time() + 2
    assert pm.on_pulse({"event_type": ChatEvent.INITIATIVE, "payload": {}}) is None


def test_c1_sweep_excludes_current_cid():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    out = []
    pm._emit = lambda event, payload=None, **k: out.append(payload)
    pm._m272_progress_cids = {"c1": 0.0, "c2": 0.0}
    pm._m272_sweep_timeouts(now=100.0, exclude_cid="c1")
    assert len(out) == 1 and out[0]["correlation_id"] == "c2"
    assert "c1" in pm._m272_progress_cids and "c2" not in pm._m272_progress_cids


def test_c3_meta_ignored_by_motivation():
    from organs.core.PulseMotivationCycle import PulseMotivationCycle
    mc = PulseMotivationCycle.__new__(PulseMotivationCycle)
    mc.experience_pool = None
    assert mc._on_inference_result({"is_meta": True, "status": "arb_rejected"})["status"] == "ignored_meta"
    assert mc._on_inference_result({"question": "q", "answer": "a"})["status"] == "skipped"


def test_d4_arb_rejected_notify():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    out = []
    pm._emit = lambda event, payload=None, **k: out.append(payload or {})
    pm._m272b_notify_arb_rejected({"content": "问题", "correlation_id": "c9"}, "busy")
    assert out and out[-1]["status"] == "arb_rejected" and out[-1]["source"] == "mouth_arb"


def test_d4_arb_summary_after_20():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    logs = []
    pm._log = lambda level, msg, *a, **k: logs.append(str(msg))
    pm._m49386_arbitrate("MouthEvent.SPEAK", "holder")
    for _ in range(20):
        pm._m49386_arbitrate("ChatEvent.INITIATIVE", "test")
    assert any("[493.86] arb" in x for x in logs)


def test_liver_external_source():
    from organs.body.PulseLiver import PulseLiver
    assert PulseLiver._m272_is_external_source({"source_organ": "PulseLung"})
    assert PulseLiver._m272_is_external_source({"source": "subagent"})
    assert not PulseLiver._m272_is_external_source({"source_organ": "代码学习"})


def test_liver_external_marking_and_gate():
    from organs.body.PulseLiver import PulseLiver
    class _Kal:
        def __init__(self): self.nodes = []
        def add_node(self, n): self.nodes.append(n)
    liver = PulseLiver.__new__(PulseLiver)
    liver.organ_name = "肝"
    liver._log = lambda *a, **k: None
    liver.node_pool = object()
    liver._kal = _Kal()
    liver._m380_digest_seen = lambda *a, **k: False
    liver._on_digest_knowledge({"content": "外部参考：技术架构是系统组合方式。",
                                "source_organ": "PulseLung"})
    assert liver._kal.nodes
    n = liver._kal.nodes[-1]
    assert n.source == "llm_unverified" and str(n.space_path) == "/外部参考/"
    iw = _iw()
    assert not iw._m271_node_allowed(n)


def test_mouth_timeout_progress_only():
    from organs.motor.PulseMouth import PulseMouth
    pm = PulseMouth.__new__(PulseMouth)
    pm._log = lambda *a, **k: None
    r = pm._on_speak({"content": "超时话术", "source": "cortex_watchdog",
                      "reasoning_path": "delegate_timeout", "correlation_id": "c1"})
    assert r["reason"] == "watchdog_progress_only"
    assert r.get("is_progress") is True
    assert "c1" in pm._m272_progress_cids


def test_rewrite_passes_self_check():
    iw = _iw()
    out = iw._m271_rewrite_external("作为一个数字生命体，我没有个人记忆。技术架构是系统各部分的组合方式。")
    r = iw._m271_self_check("技术架构是什么", out)
    assert r["S1"] and r["S2"] and r["S4"]
