# -*- coding: utf-8 -*-
"""493.458 A172：交互式元认知报告快速路径（只读代码健康快照，不跑全库检测器）。"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_inspector import SelfInspector
from organs.brain.PulseInnerWorld import PulseInnerWorld


class _Ctx:
    def __init__(self, q):
        self.question = q
        self.user_name = "小林"
        self.correlation_id = "cid-a172"
        self.payload = {"strategy_context": {}}
        self._strategy_context = {}
        self._reasoning_start_time = time.time()
        self._question_complexity = 0.5
        self.empathetic_note = ""
        self._memory_context = {}
        self.guidance = None


class _FakeInspector:
    def __init__(self, cache, *, poison=True):
        self.cache = cache
        self.poison = poison
        self.detect_calls = 0
        self.dyn_kwargs = {}

    def detect_code_issues(self, *a, **k):
        self.detect_calls += 1
        raise AssertionError("交互式元认知路径不得调用 detect_code_issues 全量扫描")

    def get_code_health_snapshot(self, *a, **k):
        if self.poison:
            return dict(self.cache)
        return dict(self.cache)

    def get_dynamic_state_report(self, **kw):
        self.dyn_kwargs = dict(kw)
        _n = int(kw.get("code_issues_count", 0) or 0)
        return {
            "knowledge": {"total_nodes": 12, "L1_count": 6, "L2_count": 4,
                          "L3_count": 2, "instinct_count": 0},
            "reasoning": {"recent_count": 0, "high_confidence_ratio": "0/0"},
            "learning": {"active_goal": "无"},
            "resources": {"load_level": "light"},
            "code_health": {"issues_found": _n, "status": "ok"},
            "reasoning_precision": {"overall_score": 60},
            "health": "良好",
        }


def _mk_meta_iw(inspector):
    iw = PulseInnerWorld.__new__(PulseInnerWorld)
    iw.logs = []
    iw.emits = []
    iw._log = lambda lvl, msg, *a, **k: iw.logs.append(str(msg))
    iw._emit = lambda et, payload=None, **k: iw.emits.append((et, dict(payload or {}), k))
    iw._inference_count = 0
    iw.info_field = None
    iw.node_pool = None
    iw._get_self_inspector = lambda: inspector
    return iw


def test_t01_meta_report_uses_cached_code_health_without_full_scan():
    ins = _FakeInspector({
        "available": True, "cached": True, "stale": False,
        "issues_found": 7, "status": "发现7个潜在问题",
        "source": "full_scan", "age_seconds": 12.5,
    })
    iw = _mk_meta_iw(ins)
    t0 = time.perf_counter()
    r = iw._detect_meta_cognitive_report(_Ctx("你的运行状态怎么样？"))
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, elapsed
    assert ins.detect_calls == 0
    assert r and r["status"] == "meta_cognitive_report", r
    ans = str(r["answer"])
    for heading in ("一、知识体系状态", "二、推理质量", "三、学习进展",
                    "四、资源使用", "五、代码健康", "六、综合健康评估"):
        assert heading in ans, heading
    assert "代码问题: 7个" in ans and "最近一次巡检缓存" in ans, ans
    assert ins.dyn_kwargs.get("code_issues_count") == 7, ins.dyn_kwargs
    assert any("A172" in m for m in iw.logs), iw.logs


def test_t02_meta_report_no_cache_honest_and_fast():
    ins = _FakeInspector({"available": False, "cached": False, "stale": False,
                          "issues_found": None, "status": "", "age_seconds": None})
    iw = _mk_meta_iw(ins)
    t0 = time.perf_counter()
    r = iw._detect_meta_cognitive_report(_Ctx("你的运行状态怎么样？"))
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, elapsed
    assert ins.detect_calls == 0
    assert r and r["status"] == "meta_cognitive_report"
    ans = str(r["answer"])
    assert "五、代码健康" in ans and "最近一次全量巡检数据暂缺" in ans, ans
    assert "代码问题: 0个" not in ans
    assert "代码问题: 7个" not in ans


def test_t03_real_inspector_snapshot_cache_and_poisoned_dead_code_not_called():
    si = SelfInspector()
    # 初始无缓存：诚实返回 available=False
    snap0 = si.get_code_health_snapshot()
    assert snap0["available"] is False and snap0["issues_found"] is None
    # 全量巡检成功时刷新缓存（用最小桩避免真实全量扫描）
    si._scan_all_organs = lambda: {}
    si._run_detectors = lambda _d: []
    si.report_issues_to_hub = lambda *_a, **_k: None
    si.GLOBAL_DETECTORS = {}
    out = si.detect_code_issues()
    assert out == []
    snap1 = si.get_code_health_snapshot()
    assert snap1["available"] is True and snap1["issues_found"] == 0
    assert snap1["cached"] is True and snap1["age_seconds"] is not None
    si.record_code_health_snapshot(7)
    snap2 = si.get_code_health_snapshot()
    assert snap2["available"] is True and snap2["issues_found"] == 7
    # 超 TTL 视为暂缺（不编造旧值）
    si._code_health_cache["ts"] = time.time() - 999
    snap3 = si.get_code_health_snapshot()
    assert snap3["available"] is False and snap3["stale"] is True

    # 交互路径即使在真实 inspector 上把 dead_code 设为炸雷，也不会触发它
    si2 = SelfInspector()
    si2._code_health_cache = None
    def _boom(*a, **k):
        raise AssertionError("GLOBAL_DETECTORS/dead_code 不得在交互路径同步执行")
    si2._detect_dead_code = _boom
    iw = _mk_meta_iw(si2)
    t0 = time.perf_counter()
    r = iw._detect_meta_cognitive_report(_Ctx("你的运行状态怎么样？"))
    elapsed = time.perf_counter() - t0
    assert r and r["status"] == "meta_cognitive_report", r
    assert elapsed < 2.0, elapsed
    assert "最近一次全量巡检数据暂缺" in str(r["answer"])


def test_t04_e2e_core_meta_fast_and_external_still_blocked():
    ins = _FakeInspector({"available": True, "issues_found": 5,
                          "status": "发现5个潜在问题", "age_seconds": 3.0})
    iw = _mk_meta_iw(ins)
    iw._cache_inference = lambda *a, **k: None
    iw._trace_inference = lambda *a, **k: None
    iw._enhance_answer = lambda answer, question=None, **k: answer
    iw._m49440_search_frame_goal = lambda *a, **k: ""
    iw._m456_intent_shadow = lambda *a, **k: {}
    iw._m49408_handler_live_try = lambda *a, **k: None
    iw._m269_lookup_experience = lambda q: None
    iw._ir_try_explicit_search = lambda ctx: None
    iw._m49407_priority_adjust_on = lambda: False
    iw._m49401_arbitration_shadow = lambda *a, **k: None
    iw._meta_dialog_answer = lambda q: None
    iw._read_life_state_for_answer = lambda: None
    iw._identity_answer = lambda: None
    iw._is_answerable_value = lambda v: True
    iw._fallback_answer = lambda q: "旧兜底"
    iw._knowledge_retrieve = lambda q: None
    iw._m49453_current_session = ""
    iw._conversation_memory = []
    iw._m383_last_turn = None
    iw._ir_dispatch_qica_method = lambda ctx: None
    iw._ir_run_pipeline = lambda ctx: None
    iw._ir_apply_modulations = lambda ctx: None
    iw._ir_try_derivation = lambda ctx: None
    iw._ir_decompose_and_deep_read = lambda ctx: None
    iw._ir_record_failed_domain = lambda ctx: None
    iw._ir_assemble_knowledge_answer = lambda ctx: {"status": "knowledge_local", "answer": "本地"}
    iw._ir_plan_tools = lambda ctx: None
    iw._ir_try_deep_search_pre = lambda ctx: None
    iw._ir_try_creative_solution = lambda ctx, *a: None
    iw._ir_finalize = lambda ctx: {"status": "finalize", "answer": "终态"}
    for _n in ("_detect_simple_query_local", "_detect_complaint_correction",
               "_detect_pure_emotion", "_detect_force_deep_think",
               "_detect_multi_step_task", "_detect_multi_branch_think",
               "_detect_branch_expand_request", "_detect_health_check",
               "_detect_deep_review_report", "_detect_long_term_evolution",
               "_detect_rule_reason", "_detect_experience_route",
               "_detect_conflict_exclusive", "_detect_file_analysis",
               "_detect_code_call_chain", "_detect_simple_logic",
               "_detect_composite_logic", "_detect_symbolic_reason",
               "_detect_cognitive_operator"):
        setattr(iw, _n, lambda ctx: None)
    t0 = time.perf_counter()
    r = iw._m456_request_core(_Ctx("你的运行状态怎么样？"), {})
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, elapsed
    assert r["status"] == "meta_cognitive_report", r
    assert "代码问题: 5个" in str(r["answer"])
    assert ins.detect_calls == 0
    r2 = iw._m456_request_core(_Ctx("我们公司的运行报告怎么样？"), {})
    assert r2["status"] == "meta_self_only_blocked", r2
    assert "元认知六维度评估报告" not in str(r2.get("answer") or "")
