# -*- coding: utf-8 -*-
"""493.464 A188 日志降噪与卫生四刀（除 A188-1 由 test_m449_k2_hyp_quiet 覆盖外）。

覆盖 A188-2 审计坏行聚合摘要 / A188-3 SOP 硬闸告警降噪 / A188-4 noqa 注释卫生、
PollutionTagger 原因串全局幂等剥离、ResonanceEngine 同节点同原因日志限频；
全部 tmp_path / 内存桩，不读不写生产 data/logs。
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.knowledge.PollutionTagger import PollutionTagger
from nucleus.observability import controller_audit_reader as CAR
from nucleus.synapsys.ResonanceEngine import ResonanceEngine
from nucleus.evolution import ParamPatchManager as PPM_MOD
from nucleus.evolution.ParamPatchManager import ParamPatchManager
from nucleus.evolution.EvolutionLoop import EvolutionLoop


# ================================================================ A188-2
def test_t01_audit_parse_failures_aggregate_one_line_and_count(tmp_path, monkeypatch,
                                                               caplog):
    _p1 = tmp_path / "controller_audit.log"
    _p2 = tmp_path / "controller_audit.log.1"
    now = time.time()
    good1 = {"timestamp": now - 10, "target": "https://a/", "result": "success",
             "operation": "open_url"}
    good2 = {"timestamp": now - 5, "target": "https://b/", "result": "denied",
             "reason": "outbound_guard", "operation": "open_url"}
    good3 = {"timestamp": now - 2, "target": "https://c/", "result": "error",
             "reason": "open_failed", "operation": "fetch_url"}
    _p1.write_text(
        json.dumps(good1, ensure_ascii=False) + "\n" + "{bad1\n" + "NOT-JSON\n" +
        json.dumps(good2, ensure_ascii=False) + "\n" + "[1,2\n",
        encoding="utf-8")
    _p2.write_text(
        "{bad4\n" + json.dumps(good3, ensure_ascii=False) + "\n" + "not-json\n",
        encoding="utf-8")
    monkeypatch.setattr(CAR, "_audit_paths", lambda: [str(_p1), str(_p2)])
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        snap = CAR.snapshot(window_s=86400)
    assert snap["parse_errors"] == 5, snap["parse_errors"]
    assert snap["total"] == 3 and snap["total_all"] == 3
    assert snap["by_result"].get("success") == 1
    assert snap["by_result"].get("denied") == 1
    assert snap["by_result"].get("error") == 1
    bad_logs = [r.getMessage() for r in caplog.records
                if "[controller_audit_reader]" in r.getMessage()
                and "解析失败" in r.getMessage()]
    assert len(bad_logs) == 1, bad_logs
    msg = bad_logs[0]
    assert "count=5" in msg and "汇总" in msg, msg
    assert "controller_audit.log.1" in msg and "controller_audit.log:3" in msg, msg
    # 生产审计文件未被该测试触碰（全部指向 tmp）
    assert str(_p1) != str(_p2) and _p1.exists() and _p2.exists()


# ================================================================ A188-3
class _FakeLogger:
    def __init__(self):
        self.warnings = []
        self.debugs = []
        self.infos = []

    def warning(self, msg, *a, **k):
        self.warnings.append(str(msg))

    def debug(self, msg, *a, **k):
        self.debugs.append(str(msg))

    def info(self, msg, *a, **k):
        self.infos.append(str(msg))


def _ppm():
    m = ParamPatchManager.__new__(ParamPatchManager)
    m._lock = threading.Lock()
    m._pending_patches = []
    m._applied_patches = []
    m._verify_total = 0
    m._verify_unjudged = 0
    return m


def _patch(i):
    return {"id": f"p{i}", "param": f"param_{i}", "old_value": 1,
            "new_value": 2, "status": "pending", "verified": False,
            "applied": False, "effect_verified": False}


def test_t02_parampatch_pending_empty_no_warning_and_cap_preserved(monkeypatch):
    assert PPM_MOD._HARD_CAP == 1
    assert inspect.signature(EvolutionLoop.auto_apply_param_patches).parameters[
        "max_apply"].default == 1
    fake = _FakeLogger()
    monkeypatch.setattr(PPM_MOD, "_module_logger", fake)
    m = _ppm()
    # pending=0：max_apply=3 也不再打 SOP 截断 WARNING
    res = m.auto_apply_pending(max_apply=3, auto_verify=False)
    assert res["attempted"] == 0 and res["applied"] == 0
    assert fake.warnings == [], fake.warnings
    # pending=3：硬闸只应用 1 条，且仅 1 行 WARNING（含 pending 数/请求数）
    calls = []
    m2 = _ppm()
    m2._pending_patches = [_patch(1), _patch(2), _patch(3)]
    m2.verify_patch = lambda p: (calls.append("verify") or {"verified": True})
    m2.apply_patch = lambda p: (calls.append("apply") or {"applied": True})
    fake2 = _FakeLogger()
    monkeypatch.setattr(PPM_MOD, "_module_logger", fake2)
    res2 = m2.auto_apply_pending(max_apply=3, auto_verify=False)
    assert res2["attempted"] == 1 and res2["applied"] == 1
    assert calls == ["verify", "apply"]
    assert len(fake2.warnings) == 1, fake2.warnings
    w = fake2.warnings[0]
    assert "SOP硬闸截断" in w and "pending=3" in w and "请求3" in w, w
    assert len(m2._pending_patches) == 3  # stub 不去 pending（安全语义/循环只取前1）
    # 拒绝路径不退化：max_apply=1 不触发硬闸告警；verify 拒绝仍移除并计 rejected
    m3 = _ppm()
    m3._pending_patches = [_patch(9)]
    m3.verify_patch = lambda p: {"verified": False, "issues": ["超范围"]}
    fake3 = _FakeLogger()
    monkeypatch.setattr(PPM_MOD, "_module_logger", fake3)
    res3 = m3.auto_apply_pending(max_apply=1, auto_verify=False)
    assert res3["rejected"] == 1 and res3["applied"] == 0
    assert m3._pending_patches == []
    assert fake3.warnings == []


# ================================================================ A188-4.1
def test_t03_silent_except_comment_no_invalid_noqa_directive():
    import nucleus._silent_except as SE
    src = open(SE.__file__, encoding="utf-8").read()
    # 注释里不再出现反引号包裹的非法字面 `# noqa: BLE001`；实际豁免指令保留在 except 行
    assert "`# noqa: BLE001`" not in src
    assert "except Exception:  # noqa: BLE001" in src
    # 逻辑不变：调用仍不抛
    try:
        raise ValueError("probe-464")
    except ValueError as _e:
        assert SE.silent_exc(_e, "test-464", "debug") is None


# ================================================================ A188-4.2
def test_t04_pollution_reason_global_strip_and_idempotent():
    t = PollutionTagger()
    dup_reason = " ".join(["E1:显式标记(polluted)"] * 11) + " P2:过长种子记忆节点(len=739)"
    node = {"node_id": "p464_1", "value": "x", "keywords": [], "space_path": "/x",
            "quality_flag": "polluted", "quality_reason": dup_reason}
    flag, out = t._classify_uncached(node)
    assert flag == "polluted"
    assert out.count("E1:显式标记(") == 1, out
    assert out.startswith("E1:显式标记(polluted) P2:"), out
    assert len(out) <= 200
    # 再以输出作为已存 reason 调一次：幂等不变
    node2 = dict(node, node_id="p464_2", quality_reason=out)
    flag2, out2 = t._classify_uncached(node2)
    assert (flag2, out2) == (flag, out), (out, out2)
    # 降权系数不变
    assert t.downweight_factor(dict(node, node_id="p464_3")) == pytest.approx(0.3)
    assert t.downweight_factor({"node_id": "p464_4", "value": "含[器官别名]的占位内容",
                                "keywords": [], "space_path": "/x",
                                "quality_flag": "placeholder_alias"}) == pytest.approx(0.3)
    assert t.downweight_factor({"node_id": "p464_5", "value": "正常内容",
                                "keywords": ["x"], "space_path": "/x",
                                "quality_flag": "suspect"}) == pytest.approx(0.7)


# ================================================================ A188-4.3
class _FakeTagger:
    def __init__(self, factor=0.3, reason="E1:显式标记(polluted)"):
        self.factor = factor
        self.reason = reason

    def downweight_factor(self, node):
        return self.factor

    def classify(self, node):
        return "polluted", self.reason


def test_t05_resonance_pollution_log_throttle_and_score_unchanged(monkeypatch, caplog):
    eng = ResonanceEngine()
    eng._check_polarity_block = lambda q: False
    eng._get_pollution_tagger = lambda: _FakeTagger()
    eng._get_data_quality_guard = lambda: None
    eng._knowledge_timeliness_enabled = lambda: False
    eng._get_semantic_cfg = lambda: {}
    eng._calculate_dimensions = lambda q, n, sm, rm: {
        "memory": 1.0, "space": 0.0, "logic": 0.0, "time": 0.0, "state": 0.0}
    node = {"node_id": "node:abc123456", "value": "污染节点"}
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        r1 = eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
        r2 = eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
        r3 = eng.resonate({"text": "q"}, [node], _semantic_map={}, _rule_map={})
    expected = round(ResonanceEngine.WEIGHTS["memory"] * 1.0 * 0.3, 4)
    assert r1 and r2 and r3
    assert r1[0]["score"] == expected == r2[0]["score"] == r3[0]["score"]
    logs = [r.getMessage() for r in caplog.records if "污染降权:" in r.getMessage()]
    assert len(logs) == 1, logs
    assert "node:abc123456" in logs[0]
