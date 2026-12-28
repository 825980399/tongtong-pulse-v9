# -*- coding: utf-8 -*-
"""493.467 A191：ParamPatchManager 自死锁 + 同型非重入锁 + delta schema 兼容。"""
from __future__ import annotations

import ast
import json
import os
import sys
import threading
import time
from unittest import mock

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution import ParamPatchManager as ppm
from nucleus.genesis.ConvergenceEvaluator import ConvergenceEvaluator
from nucleus.genesis.EvolutionTracker import EvolutionTracker
from nucleus.genesis.HebbianLearner import HebbianLearner
from nucleus.timeseries_store.influxdb_store import InfluxDBStore


@pytest.fixture(autouse=True)
def _no_config_change_log(monkeypatch):
    """禁止测试写生产 logs/config_changes.log。"""
    monkeypatch.setattr(config, "log_config_change", lambda *a, **k: None)


@pytest.fixture
def ppm_iso(tmp_path, monkeypatch):
    """在实例化前隔离 history / override 路径与全局安全范围。"""
    hist = tmp_path / "param_patch_history.json"
    override = tmp_path / "config_override.json"
    override.write_text(json.dumps({"RUNTIME_PARAMS": {"search_cooldown_seconds": 10},
                                    "OTHER": {"keep": 1}}), encoding="utf-8")
    monkeypatch.setattr(ppm, "_PATCH_HISTORY_PATH", str(hist))
    monkeypatch.setattr(ppm, "_CONFIG_OVERRIDE_PATH", str(override))
    saved_ranges = {k: tuple(v) for k, v in ppm._PARAM_SAFE_RANGES.items()}
    mgr = ppm.ParamPatchManager()
    try:
        yield mgr, hist, override
    finally:
        ppm._PARAM_SAFE_RANGES.clear()
        ppm._PARAM_SAFE_RANGES.update(saved_ranges)


def _run_with_timeout(fn, timeout=2.5):
    box = []

    def _target():
        box.append(("ok", fn()))

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=timeout)
    assert not t.is_alive(), f"调用超时 {timeout}s（疑似自死锁）"
    assert box and box[0][0] == "ok", box
    return box[0][1]


# ================================================================ A191-1
def test_t01_auto_rollback_ineffective_no_self_deadlock_and_file_consistent(ppm_iso):
    mgr, hist, override = ppm_iso
    patch = {
        "id": "p_a191_1",
        "param": "search_cooldown_seconds",
        "old_value": 10,
        "new_value": 20,
        "old_override_value": 10,
        "delta": 10,
        "status": "applied",
        "applied": True,
        "effect_verified": True,
        "rollback_recommended": True,
        "applied_at": time.time() - 90,
    }
    mgr._applied_patches.append(patch)
    res = _run_with_timeout(mgr.auto_rollback_ineffective, timeout=3.0)
    assert res["rolled_back"] == 1, res
    assert patch["status"] == "rolled_back"
    assert patch.get("rolled_back_at")
    _ovr = json.loads(override.read_text(encoding="utf-8"))
    assert _ovr["RUNTIME_PARAMS"]["search_cooldown_seconds"] == 10
    assert _ovr["OTHER"] == {"keep": 1}
    _hist = json.loads(hist.read_text(encoding="utf-8"))
    assert _hist["applied"][-1]["id"] == "p_a191_1"
    assert _hist["applied"][-1]["status"] == "rolled_back"
    # 再跑一次：状态已是 rolled_back，不再重复回滚
    res2 = _run_with_timeout(mgr.auto_rollback_ineffective, timeout=3.0)
    assert res2["rolled_back"] == 0


def test_t02_no_applied_patch_returns_zero_and_direct_rollback_still_works(ppm_iso):
    mgr, _hist, override = ppm_iso
    res = _run_with_timeout(mgr.auto_rollback_ineffective, timeout=3.0)
    assert res == {"rolled_back": 0, "details": []}
    # 直接 rollback_patch：外部调用语义不变，且同样在超时内返回
    patch = {
        "id": "p_a191_2",
        "param": "search_cooldown_seconds",
        "old_value": 10,
        "new_value": 15,
        "old_override_value": 10,
        "delta": 5,
        "status": "applied",
        "applied": True,
        "applied_at": time.time(),
    }
    mgr._applied_patches.append(patch)
    rb = _run_with_timeout(lambda: mgr.rollback_patch(patch), timeout=3.0)
    assert rb["rolled_back"] is True, rb
    assert patch["status"] == "rolled_back" and patch.get("rolled_back_at")
    _ovr = json.loads(override.read_text(encoding="utf-8"))
    assert _ovr["RUNTIME_PARAMS"]["search_cooldown_seconds"] == 10


# ================================================================ A191-2
def test_t03_convergence_get_stats_no_self_deadlock():
    ev = ConvergenceEvaluator()
    ev.enable()
    now = time.time()
    for i in range(12):
        ev._snapshots.append({
            "timestamp": now - (12 - i),
            "knowledge_density": 0.1 + 0.01 * i,
            "organ_synergy": 0.2 + 0.01 * i,
            "evolution_stability": 0.3 + 0.01 * i,
        })
    stats = _run_with_timeout(ev.get_stats)
    for k in ("enabled", "total_evaluations", "total_warnings",
              "convergence_status", "snapshot_count", "latest_snapshot",
              "convergence_speed"):
        assert k in stats, k
    assert stats["snapshot_count"] == 12
    assert stats["convergence_speed"].get("status") == "ok"
    # 不足 10 快照时也必须是完整结构且不卡
    ev2 = ConvergenceEvaluator()
    ev2.enable()
    stats2 = _run_with_timeout(ev2.get_stats)
    assert stats2["snapshot_count"] == 0
    assert stats2["convergence_speed"].get("status") == "insufficient_data"


def test_t04_evolution_tracker_get_stats_no_self_deadlock():
    tr = EvolutionTracker()
    tr.enable()
    for ok in (True, True, False, True):
        tr.record_mutation("进化", "p", 1, 2, success=ok, reason="t")
    tr.record_node_evolution("n1", "L1", "L2", "t")
    stats = _run_with_timeout(tr.get_stats)
    assert stats["enabled"] is True
    assert stats["total_mutations"] == 4
    assert stats["successful_mutations"] == 3
    assert stats["rolled_back_mutations"] == 1
    assert stats["history_size"] == 4
    assert stats["tracked_nodes"] == 1
    assert stats["direction"] in ("healthy", "cautious", "unstable")
    assert isinstance(stats["suggestions"], list)


def test_t05_hebbian_get_stats_no_self_deadlock():
    hb = HebbianLearner()
    hb.enable()
    hb.on_node_activated("A")
    hb.on_node_activated("B")
    hb.on_node_activated("A")
    stats = _run_with_timeout(hb.get_stats)
    assert stats["enabled"] is True
    assert stats["total_activations"] == 3
    assert stats["connection_count"] >= 1
    assert isinstance(stats["top_connections"], list)
    assert stats["top_connections"], "应至少有 1 条强连接"
    assert set(stats["top_connections"][0]) == {"nodes", "weight", "cooccurrences"}


def test_t06_influx_close_no_self_deadlock():
    store = InfluxDBStore()
    store._buffer.append({"measurement": "m", "tags": {}, "fields": {"v": 1}})
    _run_with_timeout(store.close, timeout=2.5)
    assert store._client is None
    assert store._available is False


def test_t07_ast_no_public_same_lock_call_inside_with_self_lock():
    """轻量 AST 回归：上述 4 个文件 with self._lock 体内不再直接调用会取同锁的公开方法。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    targets = {
        os.path.join(root, "nucleus", "genesis", "ConvergenceEvaluator.py"): {
            "get_convergence_speed", "get_stats", "get_snapshot_history"},
        os.path.join(root, "nucleus", "genesis", "EvolutionTracker.py"): {
            "evaluate_evolution_direction", "get_stats", "get_mutation_history",
            "get_evolution_suggestions"},
        os.path.join(root, "nucleus", "genesis", "HebbianLearner.py"): {
            "get_top_connections", "get_stats", "get_node_connections",
            "get_state_snapshot"},
        os.path.join(root, "nucleus", "timeseries_store", "influxdb_store.py"): {
            "flush", "close", "write_point", "write_points", "connect"},
    }
    for path, forbidden in targets.items():
        src = open(path, encoding="utf-8").read()
        tree = ast.parse(src, filename=path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.With):
                continue
            _is_self_lock = any(
                isinstance(item.context_expr, ast.Attribute)
                and item.context_expr.attr == "_lock"
                and isinstance(item.context_expr.value, ast.Name)
                and item.context_expr.value.id == "self"
                for item in node.items
            )
            if not _is_self_lock:
                continue
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and isinstance(sub.func.value, ast.Name)
                        and sub.func.value.id == "self"
                        and sub.func.attr in forbidden):
                    pytest.fail(f"{os.path.basename(path)}: with self._lock 内调用了 self.{sub.func.attr}")


# ================================================================ A191-3
def _mixed_history():
    return [
        {"id": "h1", "param": "search_cooldown_seconds", "new_value": 15,
         "status": "applied", "effect_verified": True, "effect_result": "improved",
         "delta": 5, "applied_at": time.time()},
        {"id": "h2", "param": "search_cooldown_seconds", "new_value": 12,
         "status": "applied", "effect_verified": True, "effect_result": "improved",
         "delta": {"errors": -2, "warnings": 0}, "applied_at": time.time()},
        {"id": "h3", "param": "search_cooldown_seconds", "new_value": 8,
         "status": "applied", "effect_verified": True, "effect_result": "ineffective",
         "delta": None, "applied_at": time.time()},
        {"id": "h4", "param": "search_cooldown_seconds", "new_value": 4,
         "status": "applied", "effect_verified": True, "effect_result": "ineffective",
         "delta": {"errors": 3}, "applied_at": time.time()},
    ]


def test_t08_mixed_delta_history_readers_do_not_crash(ppm_iso):
    mgr, _hist, _override = ppm_iso
    mgr._applied_patches = _mixed_history()
    learn = mgr.learn_from_history(min_samples=3)
    assert "error" not in learn, learn
    assert learn["total_patches"] == 4
    assert learn["effective_patches"] == 2
    assert learn["stats"]["unique_params"] == 1
    optimal = mgr.get_optimal_params()
    assert optimal.get("search_cooldown_seconds") == 12, optimal
    saved_range = ppm._PARAM_SAFE_RANGES["search_cooldown_seconds"]
    adj = mgr.adjust_safe_ranges_from_history(min_samples=3)
    assert "error" not in adj, adj
    assert adj["stats"].get("total_params_analyzed") == 1, adj
    assert ppm._PARAM_SAFE_RANGES["search_cooldown_seconds"] == saved_range


def test_t09_verify_effect_in_process_writes_verify_delta_without_overwriting_numeric_delta(ppm_iso):
    mgr, _hist, _override = ppm_iso
    patch = {
        "id": "p_new", "param": "search_cooldown_seconds", "new_value": 15,
        "status": "applied", "applied_at": time.time() - 120,
        "effect_verified": False, "delta": 5,
    }
    mgr._applied_patches = _mixed_history() + [patch]

    class _F:
        def result(self, timeout=30):
            return {"effect": "improved", "recommendation": "keep",
                    "before_metrics": {"errors": 3},
                    "after_metrics": {"errors": 1},
                    "delta": {"errors": -2, "warnings": 0}}

    class _Pool:
        def submit(self, *a, **k):
            return _F()

    fake_mod = mock.MagicMock()
    fake_mod.get_reasoning_pool.return_value = _Pool()
    with mock.patch.dict(sys.modules, {"nucleus.reasoning.ReasoningWorkerPool": fake_mod}):
        res = mgr.verify_effect_in_process(log_file="ignored.log")
    assert res["completed"] == 1, res
    assert patch["delta"] == 5, "数值参数 delta 不得再被 verify 覆盖"
    assert patch["verify_delta"] == {"errors": -2, "warnings": 0}
    assert res["details"][0]["error_delta"] == -2
    # 新写入后读端仍兼容
    learn = mgr.learn_from_history(min_samples=3)
    assert "error" not in learn, learn
    assert mgr.get_optimal_params().get("search_cooldown_seconds") == 12
    adj = mgr.adjust_safe_ranges_from_history(min_samples=3)
    assert "error" not in adj, adj


def test_t10_verify_patch_accepts_dict_delta_without_type_error(ppm_iso):
    mgr, _hist, _override = ppm_iso
    patch = {"id": "p_v", "param": "search_cooldown_seconds",
             "old_value": 10, "new_value": 10,
             "delta": {"errors": -2}, "reason": "dict delta"}
    res = mgr.verify_patch(patch)
    assert res["verified"] is True, res
    assert "预期效果" in res["expected_effect"]
    # 非数值 delta 不参与方向比较
    patch2 = dict(patch, id="p_v2", delta=None)
    res2 = mgr.verify_patch(patch2)
    assert res2["verified"] is True
