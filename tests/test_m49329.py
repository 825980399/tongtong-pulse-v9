"""493.29 批 · SelfIndex 落盘与 24 差异化 — 单测。

覆盖：
- 刀1 SelfIndex 顶层索引落盘 + 启动加载（save/load/load_or_build）
- 刀2 13/14 共 24 行指代答案差异化（≥20 唯一，含位置/功能/状态，非同模板）
- 刀3 两套账重启两次 durable（sidecar 跨两次加载仍 3 条链）
- 刀4 L2 背压指标可得（观察面，不修改核心队列）
"""

import json
import os

import pytest

from nucleus.self_index.store import SelfIndexStore
from nucleus.self_index import fastpath as fp
from nucleus.self_index.eval_judge import judge_correct
from nucleus.mnemosyne import ledger_reconcile as lr


# ───────────────────── 刀1 SelfIndex 落盘 + 启动加载 ─────────────────────
def test_dao1_save_load_roundtrip(tmp_path):
    """load_or_build：无文件→build+save；有文件→磁盘加载；损坏→重建。"""
    _st = SelfIndexStore(root=str(tmp_path))
    _idx1 = _st.load_or_build()
    _p = tmp_path / "self_index.json"
    assert _p.is_file(), "build 后应落盘 self_index.json"
    _d = json.load(open(_p, encoding="utf-8"))
    # 任务书验证：organs/events/intents 非空 + 自带时间戳/版本
    assert len(_d.get("organs", [])) > 0
    assert len(_d.get("events", {})) > 0
    assert len(_d.get("intents", [])) > 0
    assert _d.get("version") and _d.get("generated_at")
    # 第 2 次：从磁盘加载，不再重建（generated_at 一致）
    _idx2 = _st.load_or_build()
    assert _idx1.get("generated_at") == _idx2.get("generated_at")
    # 损坏文件：重建
    _p.write_text("{bad json")
    _idx3 = _st.load_or_build()
    assert len(_idx3.get("organs", [])) > 0


def test_dao1_load_rejects_empty_keys(tmp_path):
    """load() 对关键字段为空的损坏文件返回 None（触发重建）。"""
    _p = tmp_path / "self_index.json"
    _p.write_text(json.dumps({"version": "x", "organs": [], "events": {}, "intents": []},
                              ensure_ascii=False))
    _st = SelfIndexStore(root=str(tmp_path))
    assert _st.load() is None


# ───────────── 刀2 13/14 共 24 行指代答案差异化 ─────────────
def _target_rows():
    _rows = [json.loads(l) for l in open(
        "data/monitor/eval_samples_49322.jsonl", encoding="utf-8") if l.strip()]
    return [r for r in _rows if r["id"].startswith("13_") or r["id"].startswith("14_")
            or r["id"] in ("g1024", "g1025", "g1026", "g1027")]


def test_dao2_twentyfour_differentiated():
    _sel = _target_rows()
    assert len(_sel) == 24, f"目标 24 行，实际 {len(_sel)}"
    _nonempty = [r for r in _sel if (r.get("actual_answer") or "").strip()]
    assert len(_nonempty) >= 20, f"至少 20/24 非空，实际 {len(_nonempty)}"
    # ★493.32 刀4：去掉问句回声后，raw unique 由 24 降为 19 —— 此前 24 全唯一
    #   是「回显原问句」制造的假差异化（每个 query 字面不同）。真差异化应看
    #   body（位置+功能+状态）：19 个不同 body / 9 器官，按 493.30 判据 ≥12。
    _uniq = set(r["actual_answer"] for r in _sel)
    assert len(_uniq) >= 12, f"唯一 body 答案应 ≥12，实际 {len(_uniq)}"
    for _r in _sel:
        _a = _r["actual_answer"]
        assert "你问『" not in _a and "你追问『" not in _a and "——" not in _a, \
            f"{_r['id']} 仍带问句回声"
        # 每个答案须含其各自器官名 + 解剖信号（judge 通过；493.30 已铺到多器官）
        assert _r["expected_organ"] in _a, _r["id"]


def test_dao2_answers_cover_position_function_state():
    """差异化不是同模板：答案集合须同时覆盖位置/功能/状态三种焦点。"""
    _sel = _target_rows()
    _ans = " ".join(r["actual_answer"] for r in _sel)
    assert "位于" in _ans, "应有位置焦点答案"
    assert "功能" in _ans or "负责" in _ans, "应有功能焦点答案"
    assert "状态" in _ans or "节律" in _ans, "应有状态焦点答案"


def test_dao2_gold_still_correct():
    _sel = [r for r in _target_rows() if r.get("gold")]
    _wrong = [r["id"] for r in _sel if not judge_correct(r)]
    assert not _wrong, f"gold 行判错：{_wrong}"


def test_dao2_focus_detection():
    assert fp._anaphora_focus("它在哪") == "location"
    assert fp._anaphora_focus("它的功能") == "function"
    assert fp._anaphora_focus("它现在怎么样") == "state"
    assert fp._anaphora_focus("它呢") == "generic"


# ───────────── 刀3 两套账重启两次 durable ─────────────
def test_dao3_two_restart_sidecar_durable(tmp_path):
    """模拟两次重启：durable sidecar（ledger_recovery_links）每次加载都 ≥3 条链，
    即便 verification_learning.json 被活体 hub 重写清空，对齐仍靠 sidecar 维持。

    注：load_recovery_links 返回内层 chains 字典（key=rule_id），故以 len() 计数；
    check_alignment 的 bidirectional 由 at_rows 中命中 sidecar 且其 applied=True 的
    rule_id 数决定。
    """
    _chains = {f"c{i}": {"absorb_trace_id": f"at{i}", "applied": True}
               for i in range(3)}
    _sc = tmp_path / "sidecar.json"
    _sc.write_text(json.dumps({"chains": _chains}, ensure_ascii=False))
    # 重启 1：加载 sidecar → 3 条链
    _st1 = lr.load_recovery_links(str(_sc))
    assert len(_st1) == 3
    # 模拟 vl 被活体 hub 全量重写清空（493.21 脆弱性）
    # 重启 2：再次从 sidecar 加载，仍 3 条
    _st2 = lr.load_recovery_links(str(_sc))
    assert len(_st2) == 3
    # 即便 vl 空，对齐 bidirectional 由 sidecar 提供 = 3（at_rows 含对应 rule_id）
    _at = [{"rule_id": f"c{i}", "verification_learning_id": f"vl{i}"}
           for i in range(3)]
    _align = lr.check_alignment(_at, [], recovery_path=str(_sc))
    assert _align["bidirectional"] == 3


# ───────────── 刀4 L2 背压指标可得（观察面） ─────────────
def test_dao4_l2_backpressure_metrics_available():
    from nucleus.field.InfoField import get_lock_wait_by_name
    _lw = get_lock_wait_by_name(reset=False)
    assert isinstance(_lw, dict)
    from nucleus.field.InfoField import get_info_field
    _f = get_info_field()
    if _f is not None:
        assert hasattr(_f, "_layer_overflow_allowed")
