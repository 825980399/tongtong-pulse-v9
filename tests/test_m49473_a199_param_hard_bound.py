# -*- coding: utf-8 -*-
"""★493.473 A199-WP1 参数硬边界测试（tmp_path/内存，不写生产 data）。"""
from __future__ import annotations

import copy
import logging
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution import ParamPatchManager as PPM


def _mgr(monkeypatch, tmp_path):
    monkeypatch.setattr(PPM, "_PATCH_HISTORY_PATH", str(tmp_path / "hist.json"))
    monkeypatch.setattr(PPM, "_CONFIG_OVERRIDE_PATH", str(tmp_path / "ov.json"))
    monkeypatch.setattr(PPM, "time", PPM.time)
    return PPM.ParamPatchManager()


def test_a199_no_range_params_rejected_ten(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_PARAM_HARD_BOUND", True)
    m = _mgr(monkeypatch, tmp_path)
    for i in range(10):
        r = m.generate_patch(f"m49473_no_range_{i}", 1, "test", source="unit")
        assert r is not None and r.get("status") == "rejected", r
        assert "白名单" in r.get("reason", ""), r
        assert r["param"] == f"m49473_no_range_{i}"


def test_a199_old_zero_absolute_cap_and_sign_direction(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_PARAM_HARD_BOUND", True)
    m = _mgr(monkeypatch, tmp_path)
    # old==0 超绝对上限拒
    monkeypatch.setattr(m, "_get_current_value", lambda name: 0)
    r = m.generate_patch("search_max_articles", 999999, "big", source="unit")
    assert r and r.get("status") == "rejected"
    # 符号/方向检查：正值参数变负 / 非正参数变正 / 非数值
    monkeypatch.setattr(m, "_get_current_value", lambda name: 10)
    r2 = m.generate_patch("search_cooldown_seconds", -5, "neg", source="unit")
    assert r2 and r2.get("status") == "rejected"
    monkeypatch.setattr(m, "_get_current_value", lambda name: -5)
    r3 = m.generate_patch("evolution_health_drop_rollback", 5, "pos", source="unit")
    assert r3 and r3.get("status") == "rejected"
    r4 = m.generate_patch("search_cooldown_seconds", "abc", "type", source="unit")
    assert r4 and r4.get("status") == "rejected"
    # verify_patch 同样拒绝
    vp = m.verify_patch({"id": "v1", "param": "search_max_articles",
                         "old_value": 0, "new_value": 999999, "reason": "x"})
    assert vp["verified"] is False and vp["issues"]


def test_a199_range_expansion_does_not_mutate_and_whitelist(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_PARAM_HARD_BOUND", True)
    m = _mgr(monkeypatch, tmp_path)
    saved = dict(PPM._PARAM_SAFE_RANGES)
    # ★493.473补正 P2-1：范围表运行期只读（MappingProxyType），直接写必须失败
    from types import MappingProxyType
    assert isinstance(PPM._PARAM_SAFE_RANGES, MappingProxyType)
    with pytest.raises(TypeError):
        PPM._PARAM_SAFE_RANGES["__probe__"] = (0, 1)
    patches = []
    for i in range(4):
        patches.append({
            "id": f"p{i}", "param": "search_cooldown_seconds",
            "effect_verified": True, "effect_result": "improved",
            "delta": 200,
        })
    m._applied_patches = patches
    res = m.adjust_safe_ranges_from_history(min_samples=3)
    assert "error" not in res
    assert dict(PPM._PARAM_SAFE_RANGES) == saved
    assert res.get("proposed")
    # 未打白名单不能更新
    assert PPM.approve_safe_range_update("search_cooldown_seconds", 0, 1000) is False
    assert dict(PPM._PARAM_SAFE_RANGES) == saved
    # 显式白名单审核后才可更新
    monkeypatch.setattr(PPM, "_M49473_RANGE_UPDATE_WHITELIST",
                        {"search_cooldown_seconds"})
    assert PPM.approve_safe_range_update("search_cooldown_seconds", 0, 1000,
                                         approved_by="unit") is True
    assert PPM._PARAM_SAFE_RANGES["search_cooldown_seconds"] == (0, 1000)
    # 恢复基线，避免污染后续用例
    assert PPM.approve_safe_range_update("search_cooldown_seconds", 1, 300,
                                         approved_by="unit-restore") is True
    assert dict(PPM._PARAM_SAFE_RANGES) == saved


def test_a199_startup_diff_logs_error_not_blocking(monkeypatch, caplog):
    monkeypatch.setattr(config, "ENABLE_M49468_PARAM_HARD_BOUND", True)
    with caplog.at_level(logging.ERROR):
        missing = PPM._m49473_log_param_range_diff()
    assert isinstance(missing, list)
    assert any("[493.473][A199-WP1]" in (r.getMessage() or "")
               for r in caplog.records) or not missing


def test_a199_legal_patch_passes_and_switch_off(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENABLE_M49468_PARAM_HARD_BOUND", True)
    m = _mgr(monkeypatch, tmp_path)
    monkeypatch.setattr(m, "_get_current_value", lambda name: 10)
    r = m.generate_patch("search_cooldown_seconds", 12, "legal", source="unit")
    assert r is not None and r.get("status") == "pending", r
    vp = m.verify_patch({"id": "vleg", "param": "search_cooldown_seconds",
                         "old_value": 10, "new_value": 12, "reason": "legal"})
    assert vp["verified"] is True, vp
    # 开关关：表外参数旧逻辑放行（不 fail-closed）
    monkeypatch.setattr(config, "ENABLE_M49468_PARAM_HARD_BOUND", False)
    r_off = m.generate_patch("m49473_missing_switch_off", 1, "off", source="unit")
    assert r_off is not None and r_off.get("status") == "pending", r_off
