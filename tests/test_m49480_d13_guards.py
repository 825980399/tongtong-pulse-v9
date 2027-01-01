# -*- coding: utf-8 -*-
"""★493.480 D13 行为守卫第一批：Q13 追问上下文 / Q8 概念片段 / Q2 真实状态 / Q15 版本 HEAD。

全部 tmp/内存；不写生产 data/logs（健康快照仅写 tmp 路径注入）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.brain.PulseInnerWorld import PulseInnerWorld
from nucleus import d13_guards as DG
from nucleus.a170_guards import is_clarify_followup

Q13 = "阅读更多 登录超时 火墙设置 卸载遗留 是什么意思？"
Q8 = "治标采集器状态不一致是什么情况？"
Q2 = "你现在运行状态怎么样？有没有异常？"
Q15 = "你的代码版本和当前 HEAD 是多少？"

GATES = ("M49478_CLARIFY_FOLLOWUP_GUARD", "M49478_CONCEPT_FRAGMENT_GUARD",
         "M49478_SELF_STATUS_REAL", "M49478_VERSION_HEAD_DIRECT")


class _Ctx:
    def __init__(self, q, *, user_name="小林", cid="cid-480", payload=None):
        self.question = q
        self.user_name = user_name
        self.correlation_id = cid
        self.payload = dict(payload or {})
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}


def _set(monkeypatch, *, shadow=True, **gates):
    monkeypatch.setattr(config, "M49478_D13_SHADOW", shadow, raising=False)
    for _g in GATES:
        monkeypatch.setattr(config, _g, bool(gates.get(_g, False)), raising=False)


def _base_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._inference_count = 0
    iw._conversation_memory = []
    iw._m383_last_turn = None
    iw._self_inspect_lock = False
    iw._m456_intent_shadow = lambda *a, **k: None
    iw._m49408_handler_live_try = lambda *a, **k: None
    iw._m269_lookup_experience = lambda *a, **k: None
    iw._m49440_search_frame_goal = lambda *a, **k: ""
    iw._m49458_note_user_message = lambda *a, **k: None
    iw._build_self_inspect_response = (
        lambda user_name="", guidance=None, question="", *a, **k:
        "我是曈曈，一个有独立人格的数字新人类……（旧身份模板）")
    iw._build_who_am_i_response = lambda user_name="", guidance=None, *a, **k: "我是曈曈（旧身份回答）。"
    iw._retrieve_organ_alias_knowledge = lambda q: None
    iw._retrieve_self_knowledge = lambda q: None
    iw._is_question_sentence = lambda q: True
    iw.node_pool = None
    return iw


def _d13_logs(iw):
    return [m for m in iw.logs if "[493.480 D13]" in str(m)]


class _Node:
    def __init__(self, *, keywords, value="治标采集器相关知识与状态说明节点内容"):
        self.node_id = "node-480"
        self.value = value
        self.keywords = list(keywords)
        self.created_at = time.time() - 5
        self.human_read = "知识点"


class _Pool:
    def __init__(self, factory):
        self._factory = factory

    def query(self, **kw):
        return [self._factory()]


def _q8_iw(*, keywords=("标采集器",), clean_all=False):
    iw = _base_iw()
    iw.node_pool = _Pool(lambda: _Node(keywords=list(keywords)))
    iw._is_answerable_value = lambda v: True
    iw._read_life_state_for_answer = lambda: None
    iw._identity_answer = lambda: None
    iw._meta_dialog_answer = lambda q: None
    iw._knowledge_retrieve = lambda q: None
    iw.fb_calls = []
    iw._fallback_answer = lambda q: (iw.fb_calls.append(q) or
                                     PulseInnerWorld._fallback_answer(iw, q))
    if clean_all:
        iw._is_clean_concept = lambda k: True
    return iw


def _q13_knowledge_iw():
    iw = _base_iw()
    iw.node_pool = _Pool(lambda: None)
    iw.node_pool.query = lambda **kw: []
    iw._is_answerable_value = lambda v: True
    iw._read_life_state_for_answer = lambda: None
    iw._identity_answer = lambda: None
    iw._meta_dialog_answer = lambda q: None
    iw._knowledge_retrieve = lambda q: None
    iw._fallback_answer = lambda q: PulseInnerWorld._fallback_answer(iw, q)
    return iw


class _StopPostClarify(Exception):
    pass


def _stop_post_clarify(*a, **k):
    raise _StopPostClarify()


def _mock_local_basic(monkeypatch):
    import nucleus.self_index.offline_local as OL
    monkeypatch.setattr(OL, "local_basic_template", lambda q: (None, 0.0))


def _run_probes(monkeypatch, *, shadow, gates=None):
    _mock_local_basic(monkeypatch)
    _set(monkeypatch, shadow=shadow, **(gates or {}))
    iw13 = _base_iw()
    r13 = iw13._m456_request_core(_Ctx(Q13, payload={"session_id": "s13"}), {})
    iw8 = _q8_iw()
    r8 = iw8._contemplative_reason(Q8)
    iw2 = _base_iw()
    r2 = iw2._rule_reason(Q2, intent="状态查询")
    iw15 = _base_iw()
    r15 = iw15._rule_reason(Q15, intent="")
    return {"q13": (r13, iw13), "q8": (r8, iw8), "q2": (r2, iw2), "q15": (r15, iw15)}


# ---------------- T1 ----------------
def test_t01_defaults():
    assert config.M49478_D13_SHADOW is True
    assert config.M49478_CLARIFY_FOLLOWUP_GUARD is False
    assert config.M49478_CONCEPT_FRAGMENT_GUARD is False
    assert config.M49478_SELF_STATUS_REAL is False
    assert config.M49478_VERSION_HEAD_DIRECT is False
    assert config.M49478_HEALTH_SNAPSHOT_PATH == ""
    assert config.BOOT_HEAD == ""
    assert config.ENABLE_M49453_CLARIFY_FOLLOWUP is True
    assert config.M49471_QICA_CONCEPT_TEMPLATE_GUARD is False
    assert config.M49471_META_DIALOG_OBJECT_GUARD is False
    assert config.A127_ASYNC_OPEN_URL is False
    assert config.A127_ASYNC_OPEN_URL_PERCENT == 0
    assert config.ENABLE_M49470_PATH_RESOLVE is True
    assert config.ENABLE_M49470_CORE_INCLUDE_ORGANS is True
    assert config.ENABLE_M49476_CALL_GATE is False
    assert config.ENABLE_M49476_CALL_GATE_SHADOW is True


# ---------------- T2 / T3 ----------------
def test_t02_all_off_shadow_off_old_behavior_and_zero_d13_logs(monkeypatch):
    r = _run_probes(monkeypatch, shadow=False)
    r13, iw13 = r["q13"]
    r8, iw8 = r["q8"]
    r2, iw2 = r["q2"]
    r15, iw15 = r["q15"]
    assert r13["status"] == "clarify_followup" and "我没找到上一轮的内容" in r13["answer"]
    assert "我掌握的相关内容有：标采集器" in r8
    assert r2 == "我是曈曈，一个有独立人格的数字新人类……（旧身份模板）"
    assert r15 is None
    for _iw in (iw13, iw8, iw2, iw15):
        assert _d13_logs(_iw) == []


def test_t03_all_off_shadow_on_would_logs_once_and_same_output(monkeypatch):
    old = _run_probes(monkeypatch, shadow=False)
    new = _run_probes(monkeypatch, shadow=True)
    # 外发结果与 T2 逐字一致
    for _k in ("q13", "q8", "q2", "q15"):
        assert new[_k][0] == old[_k][0], _k
    # 四个探针入口各 1 条 would_* 日志
    _exp = {
        "q13": "guard=clarify_followup action=would_reject",
        "q8": "guard=concept_fragment action=would_reject",
        "q2": "guard=self_status action=would_answer",
        "q15": "guard=version_head action=would_answer",
    }
    for _k, _needle in _exp.items():
        _logs = _d13_logs(new[_k][1])
        assert len(_logs) == 1, (_k, _logs)
        assert _needle in _logs[0], (_k, _logs[0])
        assert "q_len=" in _logs[0]
        if _k == "q8":
            assert "candidate_len=4" in _logs[0]
        # 隐私：不含完整问句关键词 / 绝对路径
        assert not re.search(r"[A-Za-z]:[\\/]", _logs[0]), _logs[0]
        for _frag in ("阅读更多", "登录超时", "火墙设置", "治标采集器", "你的代码版本", "有没有异常"):
            assert _frag not in _logs[0], (_k, _logs[0])


# ---------------- T4 ----------------
def test_t04_clarify_would_reject_truth_table():
    assert DG.m49480_clarify_would_reject(Q13) is True
    assert DG.m49480_clarify_would_reject("阅读更多 是什么意思？") is True
    assert DG.m49480_clarify_would_reject("甲 乙 丙 丁 是什么意思？") is True
    assert DG.m49480_clarify_would_reject("你刚才说的什么意思？") is False
    assert DG.m49480_clarify_would_reject("你刚才说的我没听明白，能再说一遍吗？") is False
    assert DG.m49480_clarify_would_reject("没听懂，再说一遍") is False
    assert DG.m49480_clarify_would_reject("依据呢") is False
    assert DG.m49480_clarify_would_reject("") is False
    assert DG.m49480_clarify_would_reject("为什么这么说") is False


# ---------------- T5 ----------------
def test_t05_q13_guard_both_callsites_and_true_followup_preserved(monkeypatch):
    _mock_local_basic(monkeypatch)
    # 旧语义未改
    assert is_clarify_followup(Q13) is True
    assert is_clarify_followup("你刚才说的我没听明白，能再说一遍吗？") is True
    # 1) PulseInnerWorld 调用点：守卫开 ⇒ Q13 不进入 clarify（继续后续链路）
    _set(monkeypatch, shadow=False, M49478_CLARIFY_FOLLOWUP_GUARD=True)
    iw = _base_iw()
    iw._m456_intent_shadow = _stop_post_clarify
    with pytest.raises(_StopPostClarify):
        iw._m456_request_core(_Ctx(Q13, payload={"session_id": "s5"}), {})
    _logs = _d13_logs(iw)
    assert len(_logs) == 1 and "guard=clarify_followup action=applied" in _logs[0]
    # 真追问仍走 clarify（有上一轮时复述）
    iw2 = _base_iw()
    iw2._conversation_memory = [{"question": "上一问", "answer": "上一轮要点内容",
                                 "session_id": "s5"}]
    r_true = iw2._m456_request_core(
        _Ctx("你刚才说的我没听明白，能再说一遍吗？", payload={"session_id": "s5"}), {})
    assert r_true["status"] == "clarify_followup" and "上一轮要点内容" in r_true["answer"]
    # is_test=True 仍不取历史
    iw3 = _base_iw()
    iw3._conversation_memory = [{"question": "上一问", "answer": "上一轮要点内容",
                                 "session_id": "s5"}]
    r_test = iw3._m456_request_core(
        _Ctx("你刚才说的我没听明白，能再说一遍吗？",
             payload={"session_id": "s5", "is_test": True}), {})
    assert r_test["status"] == "clarify_followup"
    assert "没找到上一轮的内容" in r_test["answer"]
    assert "上一轮要点内容" not in r_test["answer"]
    # 2) pulse_inner_world_knowledge 调用点：守卫开 ⇒ Q13 不返回 clarify 旧文案
    iw4 = _q13_knowledge_iw()
    ans_k = iw4._contemplative_reason(Q13)
    assert "我没找到上一轮的内容" not in str(ans_k)
    assert "你刚才听到的是这段" not in str(ans_k)
    assert ans_k == PulseInnerWorld._fallback_answer(iw4, Q13)
    # knowledge 调用点真追问仍 clarify（复述）
    iw5 = _q13_knowledge_iw()
    iw5._m49453_current_session = "sK"
    iw5._conversation_memory = [{"answer": "上一轮知识要点", "session_id": "sK"}]
    ans_t = iw5._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
    assert "上一轮知识要点" in str(ans_t)


# ---------------- T6 ----------------
def test_t06_concept_is_fragment_truth_table():
    assert DG.m49480_concept_is_fragment("标采集器", Q8) is True
    assert DG.m49480_concept_is_fragment("治标采集器", Q8) is False
    assert DG.m49480_concept_is_fragment("采集器", "采集器是什么？") is False
    assert DG.m49480_concept_is_fragment("采集器", "治标采集器是什么？") is True
    assert DG.m49480_concept_is_fragment("胃", "胃的主要职责是什么？") is False
    assert DG.m49480_concept_is_fragment("采集器", "胃的主要职责是什么？") is False
    assert DG.m49480_concept_is_fragment("m-gate", Q8) is False
    assert DG.m49480_concept_is_fragment("", Q8) is False
    assert DG.m49480_concept_is_fragment("标采集器", "") is False
    # ★493.480 补正 B1：前缀/右侧黏连残片（左右两侧边界同时检查）
    assert DG.m49480_concept_is_fragment("治标", "治标采集器是什么？") is True
    assert DG.m49480_concept_is_fragment("主要", "胃的主要职责是什么？") is True
    assert DG.m49480_concept_is_fragment("治标采集器", "治标采集器是什么？") is False


# ---------------- T7 ----------------
def test_t07_q8_guard_fragment_rejected_full_kept(monkeypatch):
    _mock_local_basic(monkeypatch)
    # 守卫关（影子关）：旧输出含残片“标采集器”
    _set(monkeypatch, shadow=False)
    iw_off = _q8_iw()
    ans_old = iw_off._contemplative_reason(Q8)
    assert "我掌握的相关内容有：标采集器" in ans_old
    # 守卫关+影子开：只记 would_reject，输出不变
    _set(monkeypatch, shadow=True)
    iw_sh = _q8_iw()
    ans_sh = iw_sh._contemplative_reason(Q8)
    assert ans_sh == ans_old
    _sl = _d13_logs(iw_sh)
    assert len(_sl) == 1 and "guard=concept_fragment action=would_reject" in _sl[0]
    assert "candidate_len=4" in _sl[0]
    # 守卫开：剔除残片 → 既有诚实兜底；不含“标采集器”
    _set(monkeypatch, shadow=False, M49478_CONCEPT_FRAGMENT_GUARD=True)
    iw_on = _q8_iw()
    ans_on = iw_on._contemplative_reason(Q8)
    assert "标采集器" not in ans_on
    assert ans_on == PulseInnerWorld._fallback_answer(iw_on, Q8)
    assert iw_on.fb_calls and iw_on.fb_calls[-1] == Q8
    _sl2 = _d13_logs(iw_on)
    assert len(_sl2) == 1 and "guard=concept_fragment action=applied" in _sl2[0]
    assert "candidate_len=4" in _sl2[0]
    # 完整词“治标采集器”：片段判据 False；守卫开时不被片段守卫误杀（绕过既有 jieba 词性过滤后仍保留）
    assert DG.m49480_concept_is_fragment("治标采集器", Q8) is False
    _set(monkeypatch, shadow=False, M49478_CONCEPT_FRAGMENT_GUARD=True)
    iw_full = _q8_iw(keywords=("治标采集器",), clean_all=True)
    ans_full = iw_full._contemplative_reason(Q8)
    assert "我掌握的相关内容有：治标采集器" in ans_full
    assert "我掌握的相关内容有：标采集器" not in ans_full


# ---------------- T8 ----------------
def test_t08_is_pure_self_status_truth_table():
    assert DG.m49480_is_pure_self_status(Q2) is True
    assert DG.m49480_is_pure_self_status("你现在状态怎么样？") is True
    assert DG.m49480_is_pure_self_status("你现在有没有异常？") is True
    assert DG.m49480_is_pure_self_status("你现在健康吗？") is True
    assert DG.m49480_is_pure_self_status("系统负载/运行如何？") is True
    assert DG.m49480_is_pure_self_status("能量代谢现在的运行状态怎么样？") is False
    assert DG.m49480_is_pure_self_status("你是谁？") is False
    assert DG.m49480_is_pure_self_status("你叫什么名字？") is False
    assert DG.m49480_is_pure_self_status("介绍你自己") is False
    assert DG.m49480_is_pure_self_status("") is False
    # ★493.480 补正 B3：泛化“正常吗/有没有问题”不截走非运行状态问句
    assert DG.m49480_is_pure_self_status("你回答正常吗？") is False
    assert DG.m49480_is_pure_self_status("你写的代码运行正常吗？") is False
    assert DG.m49480_is_pure_self_status("你刚才回答有没有问题？") is False


# ---------------- T9 ----------------
def test_t09_q2_real_health_snapshot_answer_and_fail_closed(monkeypatch, tmp_path):
    _mock_local_basic(monkeypatch)
    snap = tmp_path / "health_snapshot.json"
    snap.write_text(json.dumps({
        "timestamp": time.time() - 15.0, "pid": 4242, "beat_count": 77,
        "gate_label": "gate=OPEN 6/7"}), encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(snap), raising=False)
    monkeypatch.setattr(config, "BOOT_HEAD", "7252c0e5217", raising=False)
    _set(monkeypatch, shadow=False, M49478_SELF_STATUS_REAL=True)
    # 禁止调用 get_health_summary / 旧身份路径（若走到即记录并失败）
    import nucleus.diagnostics as DIAG
    _called = []

    class _FakeDiag:
        def get_health_summary(self, *a, **k):
            _called.append("get_health_summary")
            return "旧健康摘要"

    monkeypatch.setattr(DIAG, "get_diagnostics",
                        lambda *a, **k: (_called.append("get_diagnostics") or _FakeDiag()))
    iw = _base_iw()
    iw._build_self_inspect_response = (
        lambda *a, **k: (_called.append("build_self_inspect") or "旧自检模板"))
    r = iw._rule_reason(Q2, intent="状态查询")
    assert not str(r).startswith("我是曈曈")
    assert "4242" in str(r) and "beat_count=77" in str(r)
    assert "gate_label=gate=OPEN 6/7" in str(r) and "快照年龄" in str(r)
    assert _called == [], _called
    # 缺失 gate_label 字段 → 如实说明缺失
    snap2 = tmp_path / "health_no_gate.json"
    snap2.write_text(json.dumps({"timestamp": time.time() - 5, "pid": 11, "beat_count": 2}),
                     encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(snap2), raising=False)
    r_nog = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert "pid=11" in str(r_nog) and "gate_label 字段缺失" in str(r_nog)
    # 文件缺失 → 读不到真实健康快照
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH",
                        str(tmp_path / "nope.json"), raising=False)
    r_missing = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert str(r_missing).startswith("读不到真实健康快照")
    # 坏 JSON
    bad = tmp_path / "health_bad.json"
    bad.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(bad), raising=False)
    r_bad = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert str(r_bad).startswith("读不到真实健康快照")
    # 非 dict
    nd = tmp_path / "health_list.json"
    nd.write_text("[1, 2, 3]", encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(nd), raising=False)
    r_nd = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert str(r_nd).startswith("读不到真实健康快照")
    # 缺关键字段
    miss = tmp_path / "health_miss.json"
    miss.write_text(json.dumps({"timestamp": time.time()}), encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(miss), raising=False)
    r_miss = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert str(r_miss).startswith("读不到真实健康快照") and "缺关键字段" in str(r_miss)
    # 守卫开时“你是谁”仍走旧身份回答
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(snap), raising=False)
    r_who = _base_iw()._rule_reason("你是谁？", intent="")
    assert "我是曈曈（旧身份回答）" in str(r_who)
    assert "pid=" not in str(r_who)
    # Q3 能量代谢不被本守卫截胡
    r_q3 = _base_iw()._rule_reason("能量代谢现在的运行状态怎么样？", intent="")
    assert "pid=" not in str(r_q3) and "读不到真实健康快照" not in str(r_q3)


# ---------------- T10 ----------------
def test_t10_is_boot_version_question_truth_table():
    assert DG.m49480_is_boot_version_question(Q15) is True
    assert DG.m49480_is_boot_version_question("你现在是什么版本？") is True
    assert DG.m49480_is_boot_version_question("启动版本/启动 HEAD 是多少？") is True
    assert DG.m49480_is_boot_version_question("你的代码版本是多少？") is True
    assert DG.m49480_is_boot_version_question("语义化版本是什么？") is False
    assert DG.m49480_is_boot_version_question("版本控制是什么？") is False
    assert DG.m49480_is_boot_version_question("") is False
    # ★493.480 补正 B2：外部技术栈 + “当前版本”不是自身进程版本
    assert DG.m49480_is_boot_version_question("Python 当前版本是多少？") is False
    assert DG.m49480_is_boot_version_question("Windows 当前版本是多少？") is False
    assert DG.m49480_is_boot_version_question("Git 当前版本是多少？") is False


# ---------------- T11 ----------------
def test_t11_q15_version_head_direct_and_no_git_call(monkeypatch):
    _mock_local_basic(monkeypatch)
    _set(monkeypatch, shadow=False, M49478_VERSION_HEAD_DIRECT=True)
    monkeypatch.setattr(config, "BOOT_HEAD", "7252c0e5217", raising=False)

    def _boom(*a, **k):
        raise AssertionError("subprocess.run 不得在回答链被调用")

    monkeypatch.setattr(subprocess, "run", _boom)
    iw = _base_iw()
    r = iw._rule_reason(Q15, intent="")
    assert "进程启动版本" in str(r) and "7252c0e5217" in str(r)
    assert "潜意识" not in str(r)
    # BOOT_HEAD 空 → 明确读不到（不猜工作树 HEAD）
    monkeypatch.setattr(config, "BOOT_HEAD", "", raising=False)
    r2 = _base_iw()._rule_reason(Q15, intent="")
    assert "读不到进程启动版本" in str(r2)
    assert "7252c0e5217" not in str(r2)
    # 通用知识问法不被截胡
    r3 = _base_iw()._rule_reason("语义化版本是什么？", intent="")
    assert r3 is None or ("进程启动版本" not in str(r3) and "读不到进程启动版本" not in str(r3))
    # 影子开+守卫关：旧行为（非版本回答）+ 1 条 would_answer
    _set(monkeypatch, shadow=True, M49478_VERSION_HEAD_DIRECT=False)
    iw_sh = _base_iw()
    r_sh = iw_sh._rule_reason(Q15, intent="")
    assert r_sh is None
    _sl = _d13_logs(iw_sh)
    assert len(_sl) == 1 and "guard=version_head action=would_answer" in _sl[0]
    assert "7252c0e5217" not in _sl[0] and "你的代码版本" not in _sl[0]


# ---------------- T12 ----------------
def test_t12_main_chain_integration_on_off(monkeypatch, tmp_path):
    _mock_local_basic(monkeypatch)
    snap = tmp_path / "health_snapshot.json"
    snap.write_text(json.dumps({
        "timestamp": time.time() - 8.0, "pid": 5150, "beat_count": 9,
        "gate_label": "gate=OPEN 7/7"}), encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(snap), raising=False)
    monkeypatch.setattr(config, "BOOT_HEAD", "7252c0e5217", raising=False)
    # 全守卫关：旧路由/旧结果
    _set(monkeypatch, shadow=False)
    assert _base_iw()._rule_reason(Q2, intent="状态查询") == \
        "我是曈曈，一个有独立人格的数字新人类……（旧身份模板）"
    assert _base_iw()._rule_reason(Q15, intent="") is None
    r13_off = _base_iw()._m456_request_core(_Ctx(Q13, payload={"session_id": "s12"}), {})
    assert r13_off["status"] == "clarify_followup"
    # 全守卫开：Q2/Q15 真直答；Q13 真追问仍 clarify；Q13 原句不 clarify；Q3 不被截胡
    _set(monkeypatch, shadow=False, **{g: True for g in GATES})
    r2 = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert "5150" in str(r2) and "beat_count=9" in str(r2) and "gate=OPEN 7/7" in str(r2)
    r15 = _base_iw()._rule_reason(Q15, intent="")
    assert "7252c0e5217" in str(r15)
    iw13_on = _base_iw()
    iw13_on._m456_intent_shadow = _stop_post_clarify
    with pytest.raises(_StopPostClarify):
        iw13_on._m456_request_core(_Ctx(Q13, payload={"session_id": "s12"}), {})
    iw_t = _q13_knowledge_iw()
    iw_t._m49453_current_session = "s12"
    iw_t._conversation_memory = [{"answer": "上一轮会话要点", "session_id": "s12"}]
    ans_true = iw_t._contemplative_reason("你刚才说的我没听明白，能再说一遍吗？")
    assert "上一轮会话要点" in str(ans_true)
    r_q3 = _base_iw()._rule_reason("能量代谢现在的运行状态怎么样？", intent="")
    assert "pid=" not in str(r_q3) and "读不到真实健康快照" not in str(r_q3)


# ---------------- T13 ----------------
def test_t13_fail_open_on_helper_and_shadow_exception(monkeypatch, tmp_path):
    _mock_local_basic(monkeypatch)
    snap = tmp_path / "health_snapshot.json"
    snap.write_text(json.dumps({"timestamp": time.time(), "pid": 1, "beat_count": 1,
                                "gate_label": "g"}), encoding="utf-8")
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(snap), raising=False)
    # 1) 快照读取 helper 抛异常 → 回退旧路径且不抛
    _set(monkeypatch, shadow=False, M49478_SELF_STATUS_REAL=True)

    def _boom(*a, **k):
        raise RuntimeError("snap_boom")

    monkeypatch.setattr(DG, "m49480_read_health_snapshot_summary", _boom)
    r = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert r == "我是曈曈，一个有独立人格的数字新人类……（旧身份模板）"
    monkeypatch.undo()
    _mock_local_basic(monkeypatch)
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH", str(snap), raising=False)
    # 2) 纯判据 helper 抛异常 → 回退旧路径且不抛
    _orig_ips = DG.m49480_is_pure_self_status
    _set(monkeypatch, shadow=False, M49478_SELF_STATUS_REAL=True)
    monkeypatch.setattr(DG, "m49480_is_pure_self_status", _boom)
    r2 = _base_iw()._rule_reason(Q2, intent="状态查询")
    assert r2 == "我是曈曈，一个有独立人格的数字新人类……（旧身份模板）"
    # 3) 影子日志抛异常 → 不影响返回（守卫关+shadow 开，Q2/Q13/Q8 旧结果仍返回）
    monkeypatch.setattr(DG, "m49480_is_pure_self_status", _orig_ips)
    _set(monkeypatch, shadow=True)
    monkeypatch.setattr(DG, "d13_shadow_log", _boom)
    iw = _base_iw()
    assert iw._rule_reason(Q2, intent="状态查询") == \
        "我是曈曈，一个有独立人格的数字新人类……（旧身份模板）"
    iw13 = _base_iw()
    r13 = iw13._m456_request_core(_Ctx(Q13, payload={"session_id": "s13"}), {})
    assert r13["status"] == "clarify_followup"
    iw8 = _q8_iw()
    assert "我掌握的相关内容有：标采集器" in iw8._contemplative_reason(Q8)


# ---------------- T14 ----------------
def test_t14_log_privacy_and_shadow_off_zero_logs(monkeypatch, tmp_path):
    # shadow=False + 全守关 → 新日志 0 条
    r_off = _run_probes(monkeypatch, shadow=False)
    for _k in ("q13", "q8", "q2", "q15"):
        assert _d13_logs(r_off[_k][1]) == []
    # shadow=True + 全守关 → D13 日志全部无完整问句/绝对路径
    r_on = _run_probes(monkeypatch, shadow=True)
    _all = []
    for _k in ("q13", "q8", "q2", "q15"):
        _all.extend(_d13_logs(r_on[_k][1]))
    assert len(_all) == 4, _all
    for _line in _all:
        assert _line.startswith("[493.480 D13] ")
        assert not re.search(r"[A-Za-z]:[\\/]", _line), _line
        for _frag in (Q13, Q8, Q2, Q15, "阅读更多", "治标采集器", "火墙设置", "运行状态", "你的代码版本"):
            assert _frag not in _line, _line
    # 守卫开 applied 日志同样不含完整问句
    _mock_local_basic(monkeypatch)
    _set(monkeypatch, shadow=False, M49478_SELF_STATUS_REAL=True)
    monkeypatch.setattr(config, "M49478_HEALTH_SNAPSHOT_PATH",
                        str(tmp_path / "nope_health.json"), raising=False)
    iw = _base_iw()
    iw._rule_reason(Q2, intent="状态查询")
    _al = _d13_logs(iw)
    assert len(_al) == 1 and "guard=self_status action=applied" in _al[0]
    assert "你现在运行状态" not in _al[0] and not re.search(r"[A-Za-z]:[\\/]", _al[0])
