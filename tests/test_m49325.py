# -*- coding: utf-8 -*-
"""493.25/493.26/493.27 批单测：判据从严 + 人工错修复 + A/B补全 + 两套账恢复。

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


def _target_ids(rows):
    return [r["id"] for r in rows
            if r["id"].startswith("13_") or r["id"].startswith("14_")
            or r["id"] in ("g1024", "g1025", "g1026", "g1027")]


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
# 刀2：3 条人工错修复 + 空答案后门 + 反例
# --------------------------------------------------------------------------
def test_13_14_true_answer_context():
    # 13/14 必须以多轮前置器官「胃」真答，而非优雅降级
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
    # 12 应为 skip：正确拒答（actual 空），不被身体结构解释误判为对
    _r = {r["id"]: r for r in _gold(_load_eval())}["12_因果哲学#0"]
    assert _r.get("expected_action") == "skip"
    _ans = fp.self_query_fastpath_explain(_r["query"]).get("answer") or ""
    assert not _ans.strip(), "12 不应作答（应 skip/拒答）"
    assert _r.get("labeled_correct") is True, "12 skip 正确拒答应判 True"


def test_judge_empty_backdoor_and_code_path():
    """493.27 刀2：5 条反例 + 解剖真答，全部判定正确。"""
    _base = {"id": "x", "expected_organ": "胃",
             "expected_action": "anaphora.adjacent", "anaphora_resolved": None}
    # 反例1：expected_organ 存在、空答案、无 resolved → 必须 False（后门堵上）
    assert judge_correct(dict(_base, actual_answer="")) is False
    # 反例2：需要上下文、无 allow_graceful → False
    assert judge_correct(dict(_base,
            actual_answer="需要前文上下文才能确定『它』指代哪个器官。")) is False
    # 反例3：需要上下文、allow_graceful=True → True（降级题）
    assert judge_correct(dict(_base,
            actual_answer="需要前文上下文才能确定『它』指代哪个器官。",
            allow_graceful=True)) is True
    # 反例4：skip + 身体结构解释 → False
    assert judge_correct({"id": "y", "expected_action": "skip",
                          "actual_answer": "身体结构解释"}) is False
    # 反例5：代码路径冒充位置/状态 → False
    assert judge_correct(dict(_base,
            actual_answer="organs/body/PulseStomach.py")) is False
    # 真答解剖事实 → True
    assert judge_correct(dict(_base,
            actual_answer="胃位于左上腹，是消化器官，负责储存和初步消化食物。")) is True


# --------------------------------------------------------------------------
# 刀1（493.27）：13/14 全量真答（不只 #0）
# --------------------------------------------------------------------------
def test_13_14_full_true_answer():
    _rows = _load_eval()
    _ids = _target_ids(_rows)
    assert len(_ids) == 24, f"目标行数={len(_ids)}，期望24"
    # 24 行至少 20 行非空
    _empties = [i for i in _ids
                if not (next(r for r in _rows if r["id"] == i)
                        .get("actual_answer") or "").strip()]
    assert len(_empties) <= 4, f"非空不足20行: {_empties}"
    # 答案含真实身体位置/状态，不出现代码路径/测试拼接提示
    for _r in _rows:
        if _r["id"] in _ids:
            _a = _r.get("actual_answer") or ""
            assert "organs/" not in _a, f"{_r['id']} 含代码路径"
            assert "代码路径" not in _a, f"{_r['id']} 含代码路径"
            assert "基于多轮前置" not in _a, f"{_r['id']} 含测试拼接提示"
    # 直接验证 fastpath：多轮指代形状 → 解剖事实（含胃 + 位置/状态信号）
    for _q in ("它呢", "它现在怎么样", "它的功能", "它在哪",
               "隔一轮再问它", "它呢（隔一轮）", "这个器官呢"):
        _ans = fp.self_query_fastpath_explain(_q, context_organ="胃").get("answer") or ""
        assert "胃" in _ans and ("左上腹" in _ans or "消化器官" in _ans), \
            f"{_q} -> {_ans[:30]}"
    # 无上下文正确拒答（空）
    assert not (fp.self_query_fastpath_explain("它呢").get("answer") or "").strip()


# --------------------------------------------------------------------------
# 刀1+刀2：100 金标全量回归（真实误答率 ≤5%）
# --------------------------------------------------------------------------
def test_eval_100_gold_no_regression():
    _rows = _load_eval()
    _gold_rows = _gold(_rows)
    assert len(_gold_rows) == 100, f"金标数={len(_gold_rows)}，期望100"
    _wrong = [r["id"] for r in _gold_rows if not r.get("labeled_correct")]
    assert not _wrong, f"金标误答: {_wrong}"


# --------------------------------------------------------------------------
# 刀3（493.27）：A/B compare 真补 answer_b + winner 真值
# --------------------------------------------------------------------------
def test_compare_truth_b_filled():
    _p = "data/monitor/shadow_rule_compare.jsonl"
    if not os.path.isfile(_p):
        pytest.skip("compare 数据未生成（运行时产物）")
    _rows = [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]
    assert len(_rows) == 3, f"compare 记录数={len(_rows)}，期望3"
    for _r in _rows:
        # 每条都有真实非空 answer_b（本地有候选）
        assert ("answer_b" in _r) and (str(_r.get("answer_b") or "").strip()), \
            f"{_r.get('query')} answer_b 空/缺失"
        # winner 有真值（a/b），不写占位符
        _w = _r.get("winner")
        assert _w in ("a", "b"), f"{_r.get('query')} winner 非真值: {_w}"
        assert "双答案待评估" not in (str(_r.get("winner_reason") or "")), \
            f"{_r.get('query')} 仍有占位符"
        # 沙箱 provenance 标注
        assert _r.get("provenance") == "offline_local_fallback"


# --------------------------------------------------------------------------
# 刀4（493.27）：两套账可复算链 + 重启持久化验证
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


def test_ledger_restart_durability():
    """493.27 刀4：模拟主账被运行时重写（vl 清空），sidecar 仍维持 3 条可复算链。"""
    _at = "data/self_index/absorb_trace.jsonl"
    if not os.path.isfile(_at):
        pytest.skip("两套账数据未生成（运行时产物）")
    _at_rows = lr.load_all_at(_at)
    _stat = lr.check_alignment(_at_rows, [])  # 模拟 vl 被活体 hub 重写清空
    assert _stat["bidirectional"] >= 3, \
        f"vl 清空后 sidecar 仍应能复算3条链: {_stat}"
    assert _stat["recovered_sidecar"] >= 3
    # 每条 applied trace 经 sidecar 均可复算完整链
    _applied = [r for r in _at_rows
                if r.get("result") in ("applied", "applied_correction_edge")]
    assert len(_applied) >= 3
    for _r in _applied:
        _c = lr.get_chain(_r["rule_id"])
        assert _c["found"] and _c["applied"] and _c["bidirectional"], \
            f"链不可复算: {_r['rule_id']}"


def test_recover_ledger_chain_live(tmp_path, monkeypatch):
    """在**真实 data 内容的副本**上跑恢复工具，断言至少 3 条完整可复算链（幂等）。

    493.31 刀2：原用例直接 ``_rec.main()`` 写生产三本账（absorb_trace /
    verification_learning / ledger_recovery_links）。改为把真实文件复制进 tmp、
    再把工具与 ledger_reconcile 的模块级路径常量注入 tmp，全程零写生产。
    """
    _at_real = "data/self_index/absorb_trace.jsonl"
    _vl_real = "data/verification_learning.json"
    _rec_real = "data/self_index/ledger_recovery_links.json"
    if not (os.path.isfile(_at_real) and os.path.isfile(_vl_real)):
        pytest.skip("两套账数据未生成（运行时产物）")
    import shutil
    _si = tmp_path / "self_index"
    _si.mkdir(parents=True, exist_ok=True)
    _at = str(_si / "absorb_trace.jsonl")
    _vl = str(tmp_path / "verification_learning.json")
    _rec_p = str(_si / "ledger_recovery_links.json")
    shutil.copy2(_at_real, _at)
    shutil.copy2(_vl_real, _vl)
    if os.path.isfile(_rec_real):
        shutil.copy2(_rec_real, _rec_p)
    import tools.m49325_recover_ledger_chain as _rec
    from nucleus.mnemosyne import verification_learning_hub as _vh
    from nucleus.mnemosyne import ledger_reconcile as _lrmod
    monkeypatch.setattr(_rec, "_AT_REL", _at, raising=False)
    monkeypatch.setattr(_rec, "_VL_REL", _vl, raising=False)
    monkeypatch.setattr(_rec, "_REC_REL", _rec_p, raising=False)
    monkeypatch.setattr(_lrmod, "_AT_REL", _at, raising=False)
    monkeypatch.setattr(_lrmod, "_VL_REL", _vl, raising=False)
    monkeypatch.setattr(_lrmod, "_RECOVERY_LINKS_REL", _rec_p, raising=False)
    monkeypatch.setattr(_vh, "DEFAULT_FILE_PATH", _vl, raising=False)
    _rc = _rec.main()
    assert _rc == 0
    _applied = [r for r in lr.load_all_at(_at)
                if r.get("result") in ("applied", "applied_correction_edge")]
    assert len(_applied) >= 3, "applied trace 不足3条"
    _all_ok = all(lr.get_chain(r["rule_id"]).get("applied")
                  and lr.get_chain(r["rule_id"]).get("bidirectional")
                  for r in _applied)
    assert _all_ok, "恢复后存在未完整链"
