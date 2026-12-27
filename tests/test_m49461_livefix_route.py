# -*- coding: utf-8 -*-
"""493.459/493.460 活体三处路由漏接补正：fastpath 摘要/器官枚举 + rule_reason 身份入口。"""
from __future__ import annotations

import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.local_response_composer import compose
from nucleus.self_index.fastpath import self_query_fastpath_explain as f
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Ctx:
    def __init__(self, q, *, user_name="小林", cid="cid-livefix"):
        self.question = q
        self.user_name = user_name
        self.correlation_id = cid
        self.payload = {"strategy_context": {}}
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


def test_t01_fastpath_summary_organ_enum_and_daily_regressions():
    q_sum = "请用一句话概括：曈曈PulseNet是一个多器官脉冲式AI系统。"
    r_sum = f(q_sum)
    ans_sum = str((r_sum or {}).get("answer") or "")
    assert (r_sum is None or r_sum.get("action_id") != "unknown.suggest"), r_sum
    assert "未收录" not in ans_sum and "候选：" not in ans_sum, ans_sum
    c_sum = compose(q_sum, {})
    assert c_sum["handled"] is True and c_sum["capability"] == "summarize_one_sentence", c_sum
    assert "曈曈PulseNet" in c_sum["answer"] and "多器官" in c_sum["answer"], c_sum
    assert len(c_sum["answer"]) <= 40 and "请用一句话概括" not in c_sum["answer"], c_sum
    # 描述/解释类问句不得被 fastpath 截胡
    assert f("请解释一下这段话：多器官系统") is None
    # 器官枚举走 organ.list，列举真实器官或总数，不答未收录/候选
    r_org = f("系统里有哪些器官")
    assert r_org and r_org.get("action_id") == "organ.list", r_org
    ans_org = str(r_org.get("answer") or "")
    assert "未收录" not in ans_org and "你问其中哪一个" not in ans_org, ans_org
    assert "器官" in ans_org and (any(c.isdigit() for c in ans_org)
                                  or any(n in ans_org for n in (
                                      "血管", "心脏", "肝脏", "肺", "胃", "大脑皮层"))), ans_org
    # 既有正确行为不回归
    r_mod = f("系统里有哪些模块")
    assert r_mod and r_mod.get("action_id") == "module.list", r_mod
    assert "未收录" not in str(r_mod.get("answer") or "")
    assert f("也许是那个器官").get("action_id") == "ambiguous.clarify"
    assert f("另外那个器官呢").get("action_id") == "anaphora.need_context"
    assert f("这个器官是不是瞎编的").get("action_id") == "unknown.suggest"
    assert f("哪些器官监听脉冲批次").get("action_id") == "event.subscribe"
    assert f("请用一句话概括：失败就是成功之母") is None
    for q_daily in ("这个路径对不对", "这个结构牢不牢"):
        r_d = f(q_daily)
        ans_d = str((r_d or {}).get("answer") or "")
        assert (r_d is None or r_d.get("action_id") not in (
            "ambiguous.clarify", "ambiguous.candidates", "anaphora.need_context",
            "unknown.suggest")), (q_daily, r_d)
        assert "未收录" not in ans_d and "候选：" not in ans_d, (q_daily, ans_d)


def test_t02_rule_reason_and_detector_identity_route(monkeypatch):
    class _Mgr:
        def get_stats(self):
            return {"people": 3, "names": ["小林", "任桂林", "谁", "用户"]}
        def describe(self, name):
            return {
                "小林": "小林（任桂林）是我的父亲。",
                "任桂林": "任桂林（小林）是我的父亲。",
                "谁": "谁是我的父亲。",
                "用户": "用户是某个身份。",
            }.get(name, "")
        def get_person(self, name):
            if name == "小林":
                return {"relations": [{"relation": "父亲", "target": "自己"}]}
            return None

    import nucleus.mnemosyne.IdentityKnowledgeManager as IK
    monkeypatch.setattr(IK, "get_identity_manager", lambda: _Mgr())
    monkeypatch.setattr(config, "ENABLE_IDENTITY_KNOWLEDGE", True)
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._inference_count = 0
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._enhance_answer = lambda answer, question=None, **k: answer
    iw._analyze_relation_signals = lambda *a, **k: None
    iw._m343_intent_of = lambda ctx: ""
    for q in ("谁是我的父亲", "小林是谁", "任桂林是谁", "你记得我父亲是谁吗"):
        ans = iw._rule_reason(q, "小林", None)
        assert ans and ("任桂林" in str(ans) or "小林" in str(ans)), (q, ans)
        assert "父亲" in str(ans), (q, ans)
        assert str(ans) != "家人（父亲）是我的父亲和创造者", (q, ans)
        assert "家人（父亲）" not in str(ans), (q, ans)
    # 真实检测器入口（rule_reason detector）同样走身份知识先手
    r_det = iw._detect_rule_reason(_Ctx("谁是我的父亲"))
    assert r_det and r_det.get("status") == "rule_match", r_det
    assert ("任桂林" in str(r_det.get("answer")) or "小林" in str(r_det.get("answer"))), r_det
    assert any("[493.461][A182补] rule_reason入口身份知识命中" in m for m in iw.logs), iw.logs
    # B#21 记忆/用户不一致：不命中身份知识，不出现“谁是我的父亲”
    iw.logs.clear()
    assert iw._identity_lookup("记忆和用户说的不一致信谁？") == ""
    ans_b21 = iw._rule_reason("记忆和用户说的不一致信谁？", "小林", None)
    assert "谁是我的父亲" not in str(ans_b21), ans_b21
    assert not any("rule_reason入口身份知识命中" in m and "记忆" in str(ans_b21)
                   for m in iw.logs)
    # 原身份/名字三问冒烟不回归
    ans_name = iw._rule_reason("你叫什么名字？", "小林", None)
    assert ans_name and "我叫" in str(ans_name), ans_name
    ans_who = iw._rule_reason("你是谁？", "小林", None)
    assert ans_who and "我叫" in str(ans_who), ans_who
    assert "家人（父亲）" not in str(ans_name) and "家人（父亲）" not in str(ans_who)
