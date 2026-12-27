# -*- coding: utf-8 -*-
"""493.462 A185：经验检索相关性门禁（默认生效、可回滚）单测。

覆盖：开关默认 True；全 False 结构特征的“长期规划领域…”经验对日常问候/天气查询
不再命中（search None + hit=False，保留真实 best_score 供诊断）；_detect_experience_route
对问候返回 None 且无固定 top_hit 命中日志；开关 False 恢复旧命中（可回滚）；
带箭头规则链/冲突/类比/样本列表/时间演化/元请求/比较/状态量等判别信号的正向经验仍命中；
覆盖控制：正/负样本数与命中去向逐条统计；仅用 tmp 临时库，不写生产 data。
"""
from __future__ import annotations

import copy
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.mnemosyne import ReasoningExperience as RX_MOD
from nucleus.mnemosyne.ReasoningExperience import ReasoningExperience
from organs.brain.PulseInnerWorld import PulseInnerWorld

_LONG_TERM_Q = "长期规划领域 长期规划领域优化 方法 技巧"
_FUTURE_TS = 1e18
_NEG_QUERIES = ["你好呀，今天在做什么？", "今天天气怎么样", "在吗", "随便聊聊吧"]


def _mk(tmp_path):
    re = ReasoningExperience(data_dir=str(tmp_path))
    re._experiences = []
    return re


def _exp_from(re, question, dtype, *, base_q=None, cap=None, conf=1.0,
              source="local"):
    q = base_q or question
    return {
        "features": copy.deepcopy(re.extract_structural_features(q)),
        "derivation_type": dtype,
        "source": source,
        "confidence": conf,
        "timestamp": _FUTURE_TS,
        "example_question": cap or q,
    }


def _long_term_exp(re):
    # 复刻生产固定误命中条：全 False 布尔特征 + length 21 + general + 低记录置信
    return {
        "features": {
            "has_sequence_numbering": False,
            "has_arrow_symbol": False,
            "has_state_description": False,
            "has_comparison_request": False,
            "has_sample_list": False,
            "has_analogy_signal": False,
            "has_conflict_signal": False,
            "has_time_evolution": False,
            "has_meta_request": False,
            "semicolon_count": 0,
            "length": 21,
            "question_type_hint": "general",
        },
        "derivation_type": "unknown",
        "source": "local_fallback",
        "confidence": 0.3,
        "record_confidence": 0.3,
        "timestamp": _FUTURE_TS,
        "example_question": _LONG_TERM_Q,
    }


def _mk_iw():
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    return iw


# ================================================================ T01
def test_t01_switch_default_on_and_rollback_off(tmp_path, monkeypatch):
    assert config.ENABLE_A185_EXPERIENCE_RELEVANCE_GATE is True
    re = _mk(tmp_path)
    re._experiences = [_long_term_exp(re)]
    # 默认门禁生效：问候/天气不再命中，但真实 best_score 保留
    for q in _NEG_QUERIES:
        res = re.search(q)
        assert res is None, q
        assert re.last_search_diagnostics["hit"] is False
        assert re.last_search_diagnostics["best_score"] >= 0.5
    # 开关 False：恢复旧打分/检索行为（可回滚，同样本命中固定条）
    monkeypatch.setattr(config, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", False,
                        raising=False)
    for q in _NEG_QUERIES:
        res = re.search(q)
        assert res is not None, q
        assert res["matched_example"] == _LONG_TERM_Q
        assert re.last_search_diagnostics["hit"] is True


# ================================================================ T02
def test_t02_route_greeting_returns_none_without_fixed_top_hit_log(tmp_path,
                                                                   monkeypatch):
    re = _mk(tmp_path)
    re._experiences = [_long_term_exp(re)]
    monkeypatch.setattr(RX_MOD, "get_reasoning_experience", lambda: re)
    monkeypatch.setattr(config, "EXPERIENCE_ROUTE_TRACE", True, raising=False)
    monkeypatch.setattr(config, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", True,
                        raising=False)
    iw = _mk_iw()
    for q in _NEG_QUERIES:
        iw.logs.clear()
        ctx = SimpleNamespace(question=q, correlation_id="cid-a185",
                              payload={})
        assert iw._detect_experience_route(ctx) is None
        # 埋点仍在（格式不删），但 hit=0 且 top_hit 不再固定为长规划条
        trace_logs = [x for x in iw.logs if "[406刀3] experience_route" in x]
        assert trace_logs, (q, iw.logs)
        assert any("hit=0" in x and 'top_hit="-"' in x for x in trace_logs), trace_logs
        assert not any('top_hit="' + _LONG_TERM_Q[:10] in x for x in trace_logs)
    # 开关 False 回滚：路由里固定 top_hit 作为命中日志重新出现（旧行为）
    monkeypatch.setattr(config, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", False,
                        raising=False)
    iw.logs.clear()
    ctx = SimpleNamespace(question=_NEG_QUERIES[0], correlation_id="cid-a185off",
                          payload={})
    iw._detect_experience_route(ctx)
    trace_logs = [x for x in iw.logs if "[406刀3] experience_route" in x]
    assert trace_logs
    assert any("hit=1" in x and 'top_hit="' + _LONG_TERM_Q[:10] in x
               for x in trace_logs), trace_logs


# ================================================================ T03
def test_t03_positive_discriminative_experiences_still_hit(tmp_path):
    re = _mk(tmp_path)
    cases = [
        ("deductive",
         "规则1→A→B；规则2→B→C，请推导最终结论",
         "规则5→X→Y；规则6→Y→Z",
         "has_arrow_symbol"),
        ("conflict_resolution",
         "节点A与节点B存在矛盾冲突，信任分50",
         "两个知识存在冲突，信任分80",
         "has_conflict_signal"),
        ("analogical",
         "请把系统A类比到系统B，做维度映射",
         "将神经网络类比为大脑结构",
         "has_analogy_signal"),
        ("inductive",
         "一、甲 二、乙 三、丙",
         "一、A 二、B 三、C",
         "has_sample_list"),
        ("long_term_evolution",
         "系统连续运行30天会有怎样演化",
         "长期推演三个月后的状态",
         "has_time_evolution"),
        ("meta_reflection",
         "请深度分析自己的推理方式",
         "你的认知策略有什么特点",
         "has_meta_request"),
        ("deductive",
         "请判断该方案是否满足约束",
         "这个属性是否包含边界",
         "has_comparison_request"),
        ("inductive",
         "学习20条知识记录",
         "运行3天后回顾",
         "has_state_description"),
    ]
    n_pos = 0
    pos_hits = 0
    for dtype, query, stored, sig in cases:
        n_pos += 1
        fq = re.extract_structural_features(query)
        fs = re.extract_structural_features(stored)
        assert fq.get(sig) is True and fs.get(sig) is True, (dtype, sig, fq, fs)
        re._experiences = [_exp_from(re, query, dtype, base_q=stored)]
        res = re.search(query)
        assert res is not None, (dtype, query)
        assert res["derivation_type"] == dtype
        assert res["confidence"] >= 0.5
        pos_hits += 1
    assert n_pos == len(cases) == 8
    assert pos_hits == n_pos


# ================================================================ T04
def test_t04_negative_and_positive_coverage_stats(tmp_path, monkeypatch):
    re = _mk(tmp_path)
    re._experiences = [_long_term_exp(re)]
    neg_total = len(_NEG_QUERIES)
    neg_blocked = 0
    for q in _NEG_QUERIES:
        assert re.search(q) is None
        assert re.last_search_diagnostics["hit"] is False
        neg_blocked += 1
    assert neg_total == 4 and neg_blocked == neg_total
    # 正向：同一条带真判别信号的经验，不同题干仍命中各自的 derivation_type
    pos_cases = [
        ("deductive", "规则1→A→B；规则2→B→C", "规则9→P→Q；规则10→Q→R"),
        ("conflict_resolution", "节点A存在矛盾冲突，信任分60",
         "两条知识存在冲突，信任分90"),
    ]
    pos_total = len(pos_cases)
    pos_hits = 0
    for dtype, query, stored in pos_cases:
        re._experiences = [_exp_from(re, query, dtype, base_q=stored)]
        res = re.search(query)
        assert res is not None and res["derivation_type"] == dtype
        pos_hits += 1
    assert pos_total == 2 and pos_hits == pos_total
    # 开关关：负样本全部恢复命中（证明差异由 A185 门禁贡献）
    monkeypatch.setattr(config, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", False,
                        raising=False)
    re._experiences = [_long_term_exp(re)]
    neg_old_hits = sum(1 for q in _NEG_QUERIES if re.search(q) is not None)
    assert neg_old_hits == neg_total == 4


# ================================================================ T05
def test_t05_no_production_data_write(tmp_path):
    re = _mk(tmp_path)
    re._experiences = [_long_term_exp(re)]
    for q in _NEG_QUERIES:
        re.search(q)
    # 仅内存/临时目录：数据文件未被创建或改写
    assert not os.path.exists(os.path.join(str(tmp_path),
                                           "reasoning_experience.json"))
# ================================================================ T06
def test_t06_generic_21char_same_vector_blocked(tmp_path, monkeypatch):
    # ★493.462 补正：全 False + length=21 的“长期规划领域…”条与 21 字普通问候
    #   特征向量逐键完全同构，也不得凭同构豁免命中（只能靠判别信号或同题复现）。
    monkeypatch.setattr(config, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", True,
                        raising=False)
    re = _mk(tmp_path)
    long_exp = _long_term_exp(re)
    re._experiences = [long_exp]
    probes = [
        "你好呀今天天气怎么样我想和你随便聊聊天吧啊",
        "你好吗今天吃了吗我想随便和你聊一聊别的事情",
        "在吗今天怎么样我想和你随便聊聊别的话题呀哈",
    ]
    for q in probes:
        assert len(q) == 21
        fq = re.extract_structural_features(q)
        # 确认探针与长规划条特征向量逐键完全同构（全 False/长度21/分号0/general）
        assert fq == long_exp["features"], q
        assert ReasoningExperience._a185_candidate_relevant(
            q, fq, long_exp, long_exp["features"]) is False
        assert re.search(q) is None, q
        assert re.last_search_diagnostics["hit"] is False
        assert re.last_search_diagnostics["best_score"] >= 0.5
    # 同题精确复现仍可命中（仅题干完全一致；其余同向量不同题干仍拦）
    same_q = probes[0]
    same_exp = dict(long_exp, example_question=same_q,
                    features=re.extract_structural_features(same_q))
    re._experiences = [same_exp]
    res_same = re.search(same_q)
    assert res_same is not None and res_same["matched_example"] == same_q
    for q in probes[1:]:
        assert re.search(q) is None, q
    # 开关 False 回滚：3 条 21 字探针恢复旧命中
    re._experiences = [long_exp]
    monkeypatch.setattr(config, "ENABLE_A185_EXPERIENCE_RELEVANCE_GATE", False,
                        raising=False)
    for q in probes:
        res = re.search(q)
        assert res is not None, q
        assert res["matched_example"] == _LONG_TERM_Q
        assert re.last_search_diagnostics["hit"] is True
