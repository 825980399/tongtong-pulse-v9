"""493.30 批 · 两套账真修与差异化定性 — 单测。

覆盖：
- 刀1 两套账真修：合并写 + sidecar vl_id 主账可解析（真实 data/ 副本，零写生产）
- 刀2 24 行差异化铺到多器官：distinct expected_organ≥6、body_unique≥12、gold 仍判对
- 刀3 内存定性定位：内存自重启机制已接线（阈值/cap/冷却）；持有者边界受控
- 刀4 components 字段补全：build() 组装构件（来源 module_graph.json，真实数据）

★493.31 刀2 适配：原 ``test_dao1_real_two_ledger_persistence`` 用 subprocess 跑
  恢复工具**直接写生产 data/**，与「pytest 零写生产观测面」冲突。改为：把真实
  三本账复制进 tmp 后跑启动自愈（数据仍是真实 data 的内容，非合成 sidecar），
  既保留「用真实数据验证」的语义，又不碰生产 mtime。真实 data/ 上的两轮重启
  验收由 ``tools/m49331_verify_restart.py``（运维脚本，非 pytest）承担。
"""

import json
import os
import shutil

import pytest

from nucleus.self_index.eval_judge import judge_correct


# ───────────────────── 刀1 两套账真修（真实 data 副本，零写生产） ─────────────────────
def test_dao1_real_two_ledger_persistence(tmp_path):
    """★用真实 data/ 三本账的副本（不是 tmp_path 合成的假 sidecar），跑启动自愈两轮，
    断言：主账 applied≥1 且 sidecar 每条链 vl_id 可在主账解析。"""
    from nucleus.mnemosyne.ledger_selfheal import diagnose, selfheal_on_startup
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    _root = str(tmp_path)
    os.makedirs(os.path.join(_root, "self_index"), exist_ok=True)
    for _src, _dst in (
        ("data/self_index/absorb_trace.jsonl", "self_index/absorb_trace.jsonl"),
        ("data/verification_learning.json", "verification_learning.json"),
        ("data/self_index/ledger_recovery_links.json",
         "self_index/ledger_recovery_links.json"),
    ):
        if os.path.isfile(_src):
            shutil.copy2(_src, os.path.join(_root, _dst))
    if not os.path.isfile(os.path.join(_root, "verification_learning.json")):
        pytest.skip("两套账真实数据未生成（运行时产物）")
    # 两轮冷启动（新建 hub 从磁盘 _load = 重启语义）
    for _n in (1, 2):
        _hub = VerificationLearningHub(
            file_path=os.path.join(_root, "verification_learning.json"))
        _res = selfheal_on_startup(hub=_hub, root=_root)
        _after = _res.get("after") or {}
        assert _after.get("main_applied", 0) >= 1, \
            f"第{_n}轮主账 applied 应≥1，实得 {_after.get('main_applied')}"
        assert not _after.get("dangling"), \
            f"第{_n}轮仍有悬空链：{_after.get('dangling')}"
    _d = diagnose(_root)
    assert _d["healthy"]
    assert len(_d["chains"]) >= 1


def test_dao1_merge_write_keeps_external_entries(tmp_path):
    """★493.30 刀1 根因修复：_save 合并写而非整文件覆盖。两个独立实例各自 load→改→
    dump，后写者不得抹掉先写者追加的条目（此前导致 sidecar vl_id 悬空）。"""
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    _p = tmp_path / "vl.json"
    _p.write_text(json.dumps({"version": "v1.0", "updated_at": 0.0, "entries": [
        {"id": "a", "applied": True}]}, ensure_ascii=False))
    # 实例1 追加一条（applied）
    _h1 = VerificationLearningHub(file_path=str(_p))
    _h1.record(organ="心", task_type="t", input_summary="x", local_result={},
               confidence=0.5, relevance_score=0.5, needs_verification=False,
               remediation_triggered=True)
    # 实例2（模拟另一写者）load 后追加一条，再 save —— 不得抹掉实例1 的条目
    _h2 = VerificationLearningHub(file_path=str(_p))
    _h2.record(organ="肝", task_type="t", input_summary="y", local_result={},
               confidence=0.5, relevance_score=0.5, needs_verification=False,
               remediation_triggered=True)
    _d = json.load(open(_p, encoding="utf-8")).get("entries", [])
    _ids = {e.get("id") for e in _d}
    assert len(_d) == 3, f"合并写后应为 3 条，实际 {len(_d)}"
    assert "a" in _ids, f"合并写丢失先写者条目 a：{_ids}"


# ───────────── 刀2 24 行差异化铺到多器官 ─────────────
def _target_rows():
    _rows = [json.loads(l) for l in open(
        "data/monitor/eval_samples_49322.jsonl", encoding="utf-8") if l.strip()]
    return [r for r in _rows if r["id"].startswith("13_") or r["id"].startswith("14_")
            or r["id"] in ("g1024", "g1025", "g1026", "g1027")]


def _body_of(ans: str) -> str:
    """取身体答案本体用于唯一性判定。

    493.32 刀4 起答案已不含问句回声/「——」分隔符，本函数是恒等映射；
    保留兼容 493.29 及更早版本的旧数据格式。
    """
    return ans.split("——", 1)[1] if "——" in ans else ans


def test_dao2_spread_multi_organ():
    _sel = _target_rows()
    assert len(_sel) == 24, f"目标 24 行，实际 {len(_sel)}"
    _orgs = set(r["expected_organ"] for r in _sel)
    assert len(_orgs) >= 6, f"distinct expected_organ={len(_orgs)} 应≥6"
    # 覆盖任务书要求的器官子集
    assert _orgs >= {"心", "肝", "肺", "肾", "肠", "脑"}


def test_dao2_body_unique_ge12():
    _sel = _target_rows()
    _bodies = set(_body_of(r["actual_answer"]) for r in _sel)
    assert len(_bodies) >= 12, f"body unique={len(_bodies)} 应≥12（非同 5 模板）"


def test_dao2_gold_still_correct():
    _sel = [r for r in _target_rows() if r.get("gold")]
    _wrong = [r["id"] for r in _sel if not judge_correct(r)]
    assert not _wrong, f"gold 行判错：{_wrong}"


def test_dao2_no_double_words():
    _sel = _target_rows()
    _bad = [r["id"] for r in _sel
            if any(d in (r["actual_answer"] or "")
                   for d in ("位于位于", "当前当前", "负责负责"))]
    assert not _bad, f"重复词行：{_bad}"


# ───────────── 刀3 内存定性定位（机制接线 + 持有者边界） ─────────────
def test_dao3_memory_auto_restart_wired():
    """内存自重启（『每 N 小时计划重启』）机制已接线且启用：阈值/cap/冷却齐全。"""
    import config
    assert config.ENABLE_MEMORY_AUTO_RESTART is True
    assert config.MEMORY_AUTO_RESTART_RSS_MB > 0
    assert config.MEMORY_RESTART_COOLDOWN_HOURS > 0


def test_dao3_holders_bounded():
    """定性定位结论：已知持有者均受边界控制，非 RSS 增长源（对照 subagent 排查）。
    - VerificationLearningHub 写入按 2000 截断（self._entries[-2000:]）
    """
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    import inspect
    _src = inspect.getsource(VerificationLearningHub)
    assert "[-2000:]" in _src, "VerificationLearningHub 写入应按 2000 截断"


# ───────────── 刀4 components 字段补全 ─────────────
def test_dao4_components_populated():
    """build() 组装构件（来源 module_graph.json 真实架构组件），components 非空。"""
    from nucleus.self_index.store import SelfIndexStore
    _si = SelfIndexStore(root="data/self_index").build()
    assert _si.get("component_count", 0) > 0, "component_count 应>0"
    assert len(_si.get("components", [])) > 0, "components 应有真实数据"
    # 落盘文件亦含 components
    _p = os.path.join("data", "self_index", "self_index.json")
    if os.path.isfile(_p):
        _d = json.load(open(_p, encoding="utf-8"))
        assert len(_d.get("components", [])) > 0
