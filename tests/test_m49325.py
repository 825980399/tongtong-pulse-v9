# -*- coding: utf-8 -*-
"""493.25 批单测：判据从严 + 3条人工错修复 + A/B补全 + 两套账恢复。

数据文件（data/monitor/*.jsonl、data/verification_learning.json、absorb_trace.jsonl）
不在 git 内，属运行时产物；本测试对数据相关项做自恢复/自校验，保证可复现。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nucleus.self_index import fastpath as fp
from nucleus.self_index.eval_judge import judge_correct
from nucleus.mnemosyne import ledger_reconcile as lr


# --------------------------------------------------------------------------
# 刀1：judge 从严
# --------------------------------------------------------------------------
def _load_eval():
    _p = "data/monitor/eval_samples_49322.jsonl"
    if not os.path.isfile(_p):
        pytest.skip("eval 数据未生成（运行时产物）")
    return [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]


def _gold(rows):
    return [r for r in rows if r.get("gold")]


def test_judge_strict_rejects_empty_anaphora():
    # 多轮指代（13#0）若实际答案空，从严判据必须判 False（揭穿假阳性）
    _row = {
        "id": "13_多轮指代紧邻#0", "expected_organ": "胃",
        "expected_action": "anaphora.adjacent", "actual_answer": "",
        "anaphora_resolved": {"organ": "胃"},
    }
    assert judge_correct(_row) is False


def test_judge_strict_rejects_fallback_garbage():
    # D 类（module）若答案是兜底垃圾，从严判据必须判 False
    _row = {
        "id": "x", "expected_organ": None, "expected_action": "module.location",
        "actual_answer": "暂不支持该功能", "expect_answer_contains": None,
    }
    assert judge_correct(_row) is False
    # 真实回答（非空非兜底）应 True
    _row2 = dict(_row, actual_answer="SelfIndexStore 在 nucleus/self_index/store.py")
    assert judge_correct(_row2) is True


# --------------------------------------------------------------------------
# 刀2：3 条人工错修复
# --------------------------------------------------------------------------
def test_13_14_true_answer_context():
    # 刀1：13/14 必须以多轮前置器官「胃」真答，而非优雅降级
    _g = {r["id"]: r for r in _gold(_load_eval())}
    for _id in ("13_多轮指代紧邻#0", "14_多轮指代隔轮#0"):
        _r = _g[_id]
        _ans = fp.self_query_fastpath_explain(
            _r["query"], context_organ="胃").get("answer") or ""
        assert _ans.strip(), f"{_id} 仍为空答案"
        assert "胃" in _ans, f"{_id} 未真答出胃：{_ans[:30]}"
        assert "需要上下文" not in _ans, f"{_id} 仍是优雅降级"
        assert _r.get("labeled_correct") is True, f"{_id} 未被判为正确"


def test_12_skip_declines():
    # 刀2.2：12 应为 skip：正确拒答（actual 空），不被身体结构解释误判为对
    _r = {r["id"]: r for r in _gold(_load_eval())}["12_因果哲学#0"]
    assert _r.get("expected_action") == "skip"
    _ans = fp.self_query_fastpath_explain(_r["query"]).get("answer") or ""
    assert not _ans.strip(), "12 不应作答（应 skip/拒答）"
    assert _r.get("labeled_correct") is True, "12 skip 正确拒答应判 True"


def test_judge_graceful_only_if_allow_graceful():
    # 刀2.1：多轮指代优雅降级仅在 allow_graceful=True 时算对，默认必须真答
    _base = {"id": "x", "expected_organ": "胃",
             "expected_action": "anaphora.adjacent",
             "anaphora_resolved": {"organ": "胃"},
             "actual_answer": "需要前文上下文才能确定『它』指代哪个器官。"}
    assert judge_correct(dict(_base)) is False            # 默认降级=错
    assert judge_correct(dict(_base, allow_graceful=True)) is True  # 显式降级=对
    _ok = dict(_base, actual_answer="胃 是身体器官，胃 在代码路径 "
                                    "organs/body/PulseStomach.py。")
    assert judge_correct(_ok) is True                     # 真答=对


# --------------------------------------------------------------------------
# 刀1+刀2：100 金标全量回归（真实误答率 ≤5%）
# --------------------------------------------------------------------------
def test_eval_100_gold_no_regression():
    _rows = _load_eval()
    _gold_rows = _gold(_rows)
    assert len(_gold_rows) == 100, f"金标数={len(_gold_rows)}，期望100"
    _wrong = [r["id"] for r in _gold_rows if not r.get("labeled_correct")]
    assert not _wrong, f"金标误答: {_wrong}"
    # 真实误答率 0%


# --------------------------------------------------------------------------
# 刀3：A/B compare 记录
# --------------------------------------------------------------------------
def test_compare_has_answer_b_and_winner_reason():
    _p = "data/monitor/shadow_rule_compare.jsonl"
    if not os.path.isfile(_p):
        pytest.skip("compare 数据未生成（运行时产物）")
    _rows = [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]
    assert len(_rows) == 3, f"compare 记录数={len(_rows)}，期望3"
    for _r in _rows:
        # 每条都有 answer_b 键（命中或如实 None）
        assert "answer_b" in _r
        # winner 有真值，或 None 且标注原因
        _w = _r.get("winner")
        assert _w is not None or _r.get("winner_reason"), \
            f"{_r.get('query')} winner 既非真值也无原因"
        # 沙箱 provenance 标注
        assert _r.get("provenance") == "offline_local_fallback"


# --------------------------------------------------------------------------
# 刀4：两套账可复算链（逻辑级，注入临时文件，确定性）
# --------------------------------------------------------------------------
def test_get_chain_complete_and_broken():
    _d = tempfile.mkdtemp()
    _at = os.path.join(_d, "absorb_trace.jsonl")
    _vl = os.path.join(_d, "verification_learning.json")
    # 完整链
    with open(_at, "w", encoding="utf-8") as _f:
        _f.write(json.dumps({"rule_id": "r1", "result": "applied",
                             "verification_learning_id": "vl1"}) + "\n")
    with open(_vl, "w", encoding="utf-8") as _f:
        json.dump({"entries": [{"id": "vl1", "applied": True,
                                "absorb_trace_id": "r1"}]}, _f)
    _c = lr.get_chain("r1", _at, _vl)
    assert _c["found"] and _c["applied"] and _c["bidirectional"]
    # 断链：verification 存在但 absorb_trace_id 不回指
    with open(_vl, "w", encoding="utf-8") as _f:
        json.dump({"entries": [{"id": "vl1", "applied": True,
                                "absorb_trace_id": "other"}]}, _f)
    _c2 = lr.get_chain("r1", _at, _vl)
    assert _c2["found"] and _c2["applied"] and not _c2["bidirectional"]


def test_check_alignment_counts():
    _d = tempfile.mkdtemp()
    _at = os.path.join(_d, "absorb_trace.jsonl")
    _vl = os.path.join(_d, "verification_learning.json")
    with open(_at, "w", encoding="utf-8") as _f:
        _f.write(json.dumps({"rule_id": "r1", "result": "applied",
                             "verification_learning_id": "vl1"}) + "\n")
    with open(_vl, "w", encoding="utf-8") as _f:
        json.dump({"entries": [{"id": "vl1", "applied": True,
                                "absorb_trace_id": "r1"}]}, _f)
    _stat = lr.check_alignment(lr.load_all_at(_at),
                               json.load(open(_vl)).get("entries", []))
    assert _stat["applied_rules"] == 1
    assert _stat["vl_applied_true"] == 1
    assert _stat["bidirectional"] == 1


def test_recover_ledger_chain_live():
    """在真实数据上跑恢复工具，断言至少 1 条完整可复算链（幂等）。"""
    _at_real = "data/self_index/absorb_trace.jsonl"
    _vl_real = "data/verification_learning.json"
    if not (os.path.isfile(_at_real) and os.path.isfile(_vl_real)):
        pytest.skip("两套账数据未生成（运行时产物）")
    import tools.m49325_recover_ledger_chain as _rec
    _rc = _rec.main()
    assert _rc == 0
    _applied = [r for r in lr.load_all_at(_at_real)
                if r.get("result") in ("applied", "applied_correction_edge")]
    _ok = any(lr.get_chain(r["rule_id"]).get("applied")
              and lr.get_chain(r["rule_id"]).get("bidirectional")
              for r in _applied)
    assert _ok, "恢复后无完整可复算链"
