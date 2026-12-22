# -*- coding: utf-8 -*-
"""★493.416 三闸窗口 W1 回归用例（T15/T16/T19/T20；含补正 B3b 与 C1 口径）。"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.brain import PulseSemanticComprehension as PSM
from nucleus.qica.IntentChannels import ALL_INTENTS


def _reset_windows():
    PSM._M348_WIN.clear()
    PSM._M351_SAME_WIN.clear()
    PSM._M416_TPL_WIN.clear()
    PSM._M416_W1_HITS = 0
    PSM._M416_W1_EMPTY_EXEMPT_WARNED = False


def _set_w1(monkeypatch, observe=False, enforce=False, exempt=None):
    monkeypatch.setattr(config, "ENABLE_M49416_GATE_WINDOW_OBSERVE", observe, raising=False)
    monkeypatch.setattr(config, "ENABLE_M49416_GATE_WINDOW_ENFORCE", enforce, raising=False)
    if exempt is None:
        exempt = ("时间日程", "状态查询", "健康检查", "身份确认")
    monkeypatch.setattr(config, "M49416_W1_EXEMPT_INTENTS", exempt, raising=False)


def _gate(local_intent, local_conf, llm_intent, llm_conf, session_key="sess"):
    return PSM.PulseSemanticComprehension._m337_override_allowed(
        local_intent, local_conf, llm_intent, llm_conf, list(ALL_INTENTS),
        session_key=session_key)


def _bucket_count(session_key, llm_intent="自我查询", llm_conf=0.92,
                  window_cap=6):
    _key = PSM._m416_tpl_key(llm_intent, llm_conf)
    _win = list(PSM._M416_TPL_WIN.get(PSM._m416_bucket_key(session_key)) or [])
    _win = _win[-window_cap:]
    return sum(1 for x in _win if x == _key)


Q2_Q8 = [
    ("Q2", "健康检查", 0.20, "自我查询", 0.92),
    ("Q3", "健康检查", 0.20, "自我查询", 0.92),
    ("Q4", "健康检查", 0.20, "自我查询", 0.92),
    ("Q5", "时间日程", 0.50, "时间日程", 0.97),
    ("Q6", "时间日程", 0.50, "时间日程", 0.95),
    ("Q7", "健康检查", 0.20, "自我查询", 0.92),
    ("Q8", "健康检查", 0.20, "自我查询", 0.92),
]


def _replay(seq, session_key="sess-q", reset_per_round=False):
    results = []
    for _name, local_i, local_c, llm_i, llm_c in seq:
        if reset_per_round:
            PSM._M348_WIN.clear()
            PSM._M351_SAME_WIN.clear()
        results.append(_gate(local_i, local_c, llm_i, llm_c, session_key=session_key))
    return results


class TestGateWindow:
    def test_t15_nine_round_q2_q8_and_enforce_c1_counts(self, monkeypatch):
        _reset_windows()
        try:
            _set_w1(monkeypatch, observe=False, enforce=False)
            res_off = _replay(Q2_Q8, session_key="sess-t15")
            assert res_off == [
                (True, "ok"), (True, "ok"), (False, "llm_constant"),
                (False, "same_intent"), (False, "same_intent"),
                (True, "ok"), (True, "ok"),
            ], res_off
            assert PSM._M416_W1_HITS == 0

            _reset_windows()
            _set_w1(monkeypatch, observe=False, enforce=True)
            res_enf = _replay(Q2_Q8, session_key="sess-t15")
            assert res_enf == [
                (True, "ok"), (True, "ok"), (False, "llm_constant"),
                (False, "same_intent"), (False, "same_intent"),
                (False, "llm_template_repeat"), (False, "llm_template_repeat"),
            ], res_enf
            # C1 入口登记：Q7/Q8 的窗口计数均为 4（Q2~Q8 全部登记）
            assert _bucket_count("sess-t15") == 4
            assert PSM._M416_W1_HITS == 2
            _win = PSM._M416_TPL_WIN["sess-t15"]
            assert len(_win) == 7
            assert sum(1 for x in _win[-6:] if x == ("自我查询", 92)) == 4
        finally:
            _reset_windows()

    def test_t16_boundary_cases_and_b3b_kmin_reductio(self, monkeypatch):
        _reset_windows()
        try:
            _set_w1(monkeypatch, observe=False, enforce=True)

            # B2 交替模板：第 3 条 493.411 拦，W1 各键计数 <3
            res_b2 = _replay([
                ("B2-1", "一般对话", 0.20, "概念解释", 0.80),
                ("B2-2", "一般对话", 0.20, "知识查询", 0.80),
                ("B2-3", "一般对话", 0.20, "概念解释", 0.80),
            ], session_key="B2")
            assert res_b2[-1] == (False, "llm_constant"), res_b2
            assert res_b2[:2] == [(True, "ok"), (True, "ok")]
            assert PSM._M416_W1_HITS == 0

            # B4 极短序列：1~2 条不误判
            res_b4 = _replay([
                ("B4-1", "一般对话", 0.20, "概念解释", 0.90),
                ("B4-2", "一般对话", 0.20, "概念解释", 0.90),
            ], session_key="B4")
            assert res_b4 == [(True, "ok"), (True, "ok")], res_b4
            assert PSM._M416_W1_HITS == 0

            # B6 置信漂移 >0.01：分属不同桶，均 <3
            res_b6 = _replay([
                ("B6-1", "一般对话", 0.20, "概念解释", 0.92),
                ("B6-2", "一般对话", 0.20, "概念解释", 0.94),
                ("B6-3", "一般对话", 0.20, "概念解释", 0.92),
            ], session_key="B6")
            assert res_b6 == [(True, "ok"), (True, "ok"), (True, "ok")], res_b6
            assert PSM._M416_W1_HITS == 0

            # B8 交替 + 等值三连：493.411 既有断言不变，W1 不叠加
            res_b8 = _replay([
                ("B8-1", "一般对话", 0.20, "概念解释", 0.80),
                ("B8-2", "一般对话", 0.20, "知识查询", 0.805),
                ("B8-3", "一般对话", 0.20, "自我查询", 0.80),
            ], session_key="B8")
            assert res_b8[-1] == (False, "llm_constant"), res_b8
            assert PSM._M416_W1_HITS == 0

            # B3b 五轮（深复制避免共享窗口影响）：默认豁免 + ENFORCE 全程不误伤
            _reset_windows()
            _set_w1(monkeypatch, observe=False, enforce=True)
            b3b = [
                ("T1", "知识查询", 0.50, "时间日程", 0.97),
                ("T2", "概念解释", 0.80, "概念解释", 0.80),
                ("T3", "知识查询", 0.50, "时间日程", 0.97),
                ("T4", "概念解释", 0.80, "概念解释", 0.80),
                ("T5", "知识查询", 0.50, "时间日程", 0.97),
            ]
            res_b3b = _replay(b3b, session_key="B3b")
            assert res_b3b == [
                (True, "ok"), (False, "same_intent"), (True, "ok"),
                (False, "same_intent"), (True, "ok"),
            ], res_b3b
            assert PSM._M416_W1_HITS == 1, "B3b T5 命中但豁免不改判"
            # K_MIN≥3 下界与 K_MIN=2 反证：空豁免 + K_MIN=2 时 T3 即误伤
            assert PSM._M416_W1_K >= 3
            _reset_windows()
            _set_w1(monkeypatch, observe=False, enforce=True, exempt=())
            monkeypatch.setattr(PSM, "_M416_W1_K", 2)
            res_k2 = _replay(b3b[:3], session_key="B3b-k2")
            assert res_k2[2] == (False, "llm_template_repeat"), res_k2
        finally:
            _reset_windows()

    def test_t19_b3b_observe_enforce_and_empty_exempt(self, monkeypatch):
        b3b = [
            ("T1", "知识查询", 0.50, "时间日程", 0.97),
            ("T2", "概念解释", 0.80, "概念解释", 0.80),
            ("T3", "知识查询", 0.50, "时间日程", 0.97),
            ("T4", "概念解释", 0.80, "概念解释", 0.80),
            ("T5", "知识查询", 0.50, "时间日程", 0.97),
        ]
        logs = []
        orig_log = PSM._m416_w1_log_warning
        PSM._m416_w1_log_warning = lambda msg, *a: logs.append(msg % a if a else msg)
        try:
            # ① 全关：结论 ok,same_intent,ok,same_intent,ok，至少一轮 allow=True
            _reset_windows()
            _set_w1(monkeypatch, observe=False, enforce=False)
            res_off = _replay(b3b, session_key="sess-t19")
            assert res_off == [
                (True, "ok"), (False, "same_intent"), (True, "ok"),
                (False, "same_intent"), (True, "ok"),
            ], res_off
            assert any(ok and why == "ok" for ok, why in res_off)
            assert PSM._M416_W1_HITS == 0
            assert logs == []

            # ② 只 OBSERVE：结论不变，1 条 semantic.gate WARNING + 计数=1
            _reset_windows()
            logs.clear()
            _set_w1(monkeypatch, observe=True, enforce=False)
            res_obs = _replay(b3b, session_key="sess-t19")
            assert res_obs == res_off
            assert PSM._M416_W1_HITS == 1, PSM._M416_W1_HITS
            assert len(logs) == 1 and "hit" in logs[0], logs

            # ③ ENFORCE（分桶+豁免）：结论仍逐字同①，无 llm_template_repeat
            _reset_windows()
            logs.clear()
            _set_w1(monkeypatch, observe=False, enforce=True)
            res_enf = _replay(b3b, session_key="sess-t19")
            assert res_enf == res_off
            assert all(why != "llm_template_repeat" for _ok, why in res_enf)

            # ④ 空豁免 + ENFORCE：T5 必须 llm_template_repeat（豁免必要反证）
            _reset_windows()
            logs.clear()
            _set_w1(monkeypatch, observe=False, enforce=True, exempt=())
            res_empty = _replay(b3b, session_key="sess-t19")
            assert res_empty[:4] == res_off[:4], res_empty
            assert res_empty[4] == (False, "llm_template_repeat"), res_empty
            assert any("为空" in m for m in logs), logs
        finally:
            PSM._m416_w1_log_warning = orig_log
            _reset_windows()

    def test_t20_session_buckets_isolated_and_bucket_cap_64(self, monkeypatch):
        _reset_windows()
        try:
            _set_w1(monkeypatch, observe=False, enforce=True)
            # A1, B1, A2, A3（每轮清 _M348_WIN/_M351 以隔离 493.348 早退，W1 桶保留）
            a_results = []
            for _i in range(3):
                PSM._M348_WIN.clear()
                PSM._M351_SAME_WIN.clear()
                a_results.append(_gate("一般对话", 0.20, "自我查询", 0.92,
                                       session_key="sessA"))
            PSM._M348_WIN.clear()
            PSM._M351_SAME_WIN.clear()
            b_result = _gate("一般对话", 0.20, "自我查询", 0.92, session_key="sessB")
            assert b_result == (True, "ok"), b_result
            assert a_results == [(True, "ok"), (True, "ok"),
                                 (False, "llm_template_repeat")], a_results
            assert _bucket_count("sessA") == 3
            assert _bucket_count("sessB") == 1
            assert len(PSM._M416_TPL_WIN) <= 64
            # 桶数上限 64：超限淘汰最旧桶
            for _i in range(70):
                PSM._M348_WIN.clear()
                PSM._M351_SAME_WIN.clear()
                _gate("一般对话", 0.20, "概念解释", 0.80, session_key=f"cap-{_i}")
            assert len(PSM._M416_TPL_WIN) <= 64, len(PSM._M416_TPL_WIN)
        finally:
            _reset_windows()
