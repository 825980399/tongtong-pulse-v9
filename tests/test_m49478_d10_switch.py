# -*- coding: utf-8 -*-
"""★493.478 D10 补启用：PATH_RESOLVE / CORE_INCLUDE_ORGANS 默认 True 与行为验证（全部 tmp/只读）。"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.data import write_guard as WG
from nucleus.evolution import approval_bridge as AB


def test_d10_defaults_true_and_other_switches_unchanged():
    assert config.ENABLE_M49470_PATH_RESOLVE is True
    assert config.ENABLE_M49470_CORE_INCLUDE_ORGANS is True
    # D10 只补这两个；其余 D13/行为开关默认保持不变
    assert config.ENABLE_M49470_ABS_PATH is False
    assert config.M49470_GOD_BASELINE_MONOTONIC is False
    assert config.ENABLE_M49470_GUARD_INNER_FAIL_CLOSED is False
    assert config.ENABLE_M49470_OBS_ATOMIC is True
    assert config.ENABLE_M49470_GOD_BASELINE_GUARD is True
    assert config.ENABLE_M49470_SELF_INDEX_ATOMIC is True
    assert config.ENABLE_M49470_TRACER_TRIM_LOCK is True
    # 493.478 D3 新开关默认
    assert config.ENABLE_M49476_CALL_GATE is False
    assert config.ENABLE_M49476_CALL_GATE_SHADOW is True
    assert config.M49476_CALL_GATE_DAY_LIMIT == 500
    assert config.M49476_CALL_GATE_WEEK_LIMIT == 2000
    # 493.477 默认关安全性开关不回退
    assert config.ENABLE_M49474_IMMUNE_PERSIST is False
    assert config.ENABLE_M49474_BOND_PERSIST is False
    assert config.ENABLE_M49474_CONSENT_PERSIST is False
    assert config.ENABLE_M49474_CONSENT_HMAC is False
    assert config.REQUIRE_CONSENT_HMAC is False
    assert config.ENABLE_M49474_PATCH_AUTO_APPLY is False
    assert config.ENABLE_M49474_WHITE_CELL_APPLY is False


def test_d10_approval_bridge_organs_core(monkeypatch):
    # 默认（两开关 True）：organs/... 与 nucleus/... 均判核心；相对路径归一后同样判核心
    assert AB._m49472_is_core_files(["organs/body/PulseLung.py"]) == ["organs/body/PulseLung.py"]
    assert AB._m49472_is_core_files(["nucleus/x.py"]) == ["nucleus/x.py"]
    assert AB._m49472_is_core_files(["./organs/body/PulseLung.py"]) == ["./organs/body/PulseLung.py"]
    assert AB._m49472_is_core_files(["nucleus_evil/x.py"]) == []
    ok_org, why = AB.scope_ok({"id": "p1", "risk_level": "低", "file": "organs/body/PulseLung.py"})
    assert ok_org is False and "核心" in why
    ok_nuc, why2 = AB.scope_ok({"id": "p2", "risk_level": "低", "file": "nucleus/x.py"})
    assert ok_nuc is False and "核心" in why2
    # 显式关闭 CORE_INCLUDE_ORGANS 时 organs 不再判核心（行为逻辑未改写）
    monkeypatch.setattr(config, "ENABLE_M49470_CORE_INCLUDE_ORGANS", False)
    assert AB._m49472_is_core_files(["organs/body/PulseLung.py"]) == []
    assert AB._m49472_is_core_files(["nucleus/x.py"]) == ["nucleus/x.py"]


def test_d10_write_guard_softlink_crossdrive_relative(tmp_path, monkeypatch):
    if os.name == "nt" and os.path.splitdrive(WG.project_root())[0].lower() != "c:":
        # 跨盘 fail-closed → 视为生产路径（真实仓库根所在盘与 C: 不同）
        assert WG.is_production_data_path("C:/Windows/x.json") is True
    (tmp_path / "data").mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "data" / "x.json").write_text("{}", encoding="utf-8")
    (other / "y.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(WG, "project_root", lambda: str(tmp_path))
    # 相对路径 / 绝对路径归一判生产 data
    assert WG.is_production_data_path(str(tmp_path / "data" / "x.json")) is True
    assert WG.is_production_data_path("./data/x.json") is True
    assert WG.is_production_data_path(str(other / "y.json")) is False
    assert WG.is_production_data_path("logs/x.log") is False
    # 软链/junction 指向 data：归一展开后判生产路径
    link = tmp_path / "dlink"
    made = False
    try:
        os.symlink(tmp_path / "data", link, target_is_directory=True)
        made = True
    except (OSError, NotImplementedError):
        import subprocess
        _r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "data")],
                            capture_output=True, text=True)
        made = (_r.returncode == 0 and os.path.exists(link))
    if not made:
        pytest.skip("symlink/junction 不可用")
    try:
        assert WG.is_production_data_path(str(link / "x.json")) is True
    finally:
        try:
            os.rmdir(link)
        except OSError as _e_rm:
            from nucleus._silent_except import silent_exc as _se
            _se(_e_rm, where="test_m49478_d10_switch.rmdir_link", level="debug")
