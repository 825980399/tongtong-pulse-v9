# -*- coding: utf-8 -*-
"""493.343：门禁分键 + intent 入参 + 元问题整句 + A65 + 可观测。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools", "ci"))


def _src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def test_j0_expected_delta_per_file():
    from cw3_consistency_gate import expected_delta_for as f
    e = {"organs/brain/PulseInnerWorld.py": {"except": 1},
         "organs/brain/pulse_inner_world_support.py": {"except": 2},
         "if": 1}
    assert f(e, "organs/brain/PulseInnerWorld.py", "except") == 1
    assert f(e, "organs/brain/pulse_inner_world_support.py", "except") == 2
    assert f(e, "organs/brain/PulseInnerWorld.py", "if") == 1
    assert f(e, "other.py", "return") is None


def test_j1_intent_param_and_early_branch():
    from organs.brain.pulse_inner_world_support import PulseInnerWorldSupportMixin as M
    o = M.__new__(M)
    o._log = lambda *a, **k: None
    o._build_self_inspect_response = lambda u, g, question="": "SELF_STATE:" + question
    assert o._rule_reason("你在干什么", intent="状态查询").startswith("SELF_STATE:")
    import inspect
    assert "intent" in inspect.signature(M._rule_reason).parameters
    assert "intent" in inspect.signature(M.rule_reason).parameters


def test_j2_meta_exact_12_cases():
    from organs.brain.pulse_inner_world_support import _m343_is_exact_meta as f
    pos = [("你在干什么", "你在干什么"), ("曈曈 上午好 你在干什么呢？", "你在干什么"),
           ("你在干嘛", "你在干嘛"), ("你最近在忙什么", "你最近在忙什么"),
           ("最近好吗", "最近好吗"), ("你有几条稳态规则", "你有几条稳态规则")]
    neg = [("我在干什么工作比较好", "在干什么"), ("你说在干嘛呢", "在干嘛"),
           ("他昨天在干什么我不知道", "在干什么"), ("在干什么这件事要看情况", "在干什么"),
           ("我们在干什么都行", "在干什么"), ("别人在忙什么与我无关", "在忙什么")]
    assert all(f(q, p) for q, p in pos)
    assert not any(f(q, p) for q, p in neg)


def test_j3_encoder_200ms_and_cooldown_scope():
    s = _src("nucleus/qica/IntentChannels.py")
    assert "min(float(wait_timeout or 0.0), 0.200)" in s
    assert 'state="disabled"' in s and 'state="loading"' in s
    assert 'st.get("state") == "disabled"' in s


def test_j4_single_silent_exc():
    s = _src("organs/brain/pulse_inner_world_support.py")
    assert "_se4939" not in s


def test_j6_liver_three_counters():
    s = _src("organs/body/PulseLiver.py")
    assert "_m343_q_with" in s and "_m343_q_without" in s and "_m343_absorbed" in s


def test_j7_report_bus_observability():
    from nucleus.reporting.report_bus import get_report_bus
    st = get_report_bus().get_stats()
    assert "accepted_without_consumed" in st
    assert "accepted_without_consumed_by_type" in st


def test_j5_star_fixes_present():
    assert "_probe_pid" in _src("tools/semantic/encoder_sidecar.py")
    assert "sidecar_exit.log" in _src("tools/semantic/encoder_sidecar.py")
    assert "_module_logger = get_module_logger(" in _src("nucleus/evolution/ParamPatchManager.py")
    assert "_module_logger" in _src("nucleus/self_inspector.py")
