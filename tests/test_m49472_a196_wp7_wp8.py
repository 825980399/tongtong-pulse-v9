# -*- coding: utf-8 -*-
"""★493.472 A196 WP7/WP8 单测（全部 tmp_path/内存，不写生产 data/logs）。"""
from __future__ import annotations

import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.data import write_guard as WG
from nucleus.data.path_utils import resolve_under_root
from nucleus.evolution import approval_bridge as AB


def test_wp7_guard_inner_fail_closed_and_status(monkeypatch):
    before = WG.get_guard_error_count()
    st0 = WG.guard_status()
    with monkeypatch.context() as mp:
        mp.setattr(WG, "reject_write",
                   lambda *a, **k: (_ for _ in ()).throw(RuntimeError("guard boom")))
        mp.setattr(config, "ENABLE_M49470_GUARD_INNER_FAIL_CLOSED", True)
        assert WG.guard_write("C:/x/y.json") is False
        st = WG.guard_status()
        assert st["guard_error"] > st0.get("guard_error", 0)
        assert WG.get_guard_error_count() == before + 1
    # 新开关关 + 旧开关 False ⇒ 旧放行（零回归）
    with monkeypatch.context() as mp:
        mp.setattr(WG, "reject_write",
                   lambda *a, **k: (_ for _ in ()).throw(RuntimeError("guard boom")))
        mp.setattr(config, "ENABLE_M49470_GUARD_INNER_FAIL_CLOSED", False)
        mp.setattr(config, "ENABLE_WRITE_GUARD_FAIL_CLOSED", False)
        assert WG.guard_write("C:/x/y.json") is True
    assert WG.get_guard_error_count() == before + 2
    # policy_reject 区分
    monkeypatch.setattr(WG, "reject_write", lambda *a, **k: True)
    st_before = WG.guard_status()["policy_reject"]
    assert WG.guard_write("C:/x/y.json", component="UT_WP7") is False
    st_after = WG.guard_status()
    assert st_after["policy_reject"] == st_before + 1
    assert st_after["last_kind"] == "policy_reject"


def test_wp7_guard_write_json_combined(monkeypatch, tmp_path):
    # ★493.478 D10：ENABLE_M49470_PATH_RESOLVE=True 下跨盘 tmp_path（C:）相对项目根（D:）被
    # fail-closed 判为生产 data 路径；本用例把临时根注入为 project_root（同盘等价夹具），
    # 保持"tmp 可写 + 生产 data 拒写"断言不变。
    monkeypatch.setattr(WG, "project_root", lambda: str(tmp_path))
    p = str(tmp_path / "ok.json")
    r = WG.guard_write_json(p, {"a": 1}, indent=2, component="UT_WP7")
    assert r["ok"] is True
    assert json.load(open(p, encoding="utf-8")) == {"a": 1}
    # 生产 data 路径在 pytest 下被 policy 拒绝，不写盘
    prod = os.path.join(str(tmp_path), "data", "_m49472_should_not_write.json")
    r2 = WG.guard_write_json(prod, {"x": 1}, component="UT_WP7")
    assert r2["ok"] is False and r2["guard"] == "refused_by_guard"
    assert not os.path.exists(prod)


def test_wp8_resolve_under_root_cases(tmp_path):
    root = str(_ROOT)
    assert resolve_under_root("./nucleus/x.py", ["nucleus/"], root=root) is True
    assert resolve_under_root(os.path.join(root, "nucleus", "x.py"),
                              ["nucleus/"], root=root) is True
    assert resolve_under_root("Nucleus/x.py", ["nucleus/"], root=root) is True
    assert resolve_under_root("nucleus/../nucleus/x.py", ["nucleus/"], root=root) is True
    assert resolve_under_root("nucleus_evil/x.py", ["nucleus/"], root=root) is False
    # 跨盘 fail-closed（Windows：C: 路径相对 D: 项目根）
    if os.name == "nt":
        assert resolve_under_root("C:/Windows/system.ini", ["nucleus/"], root=root) is True
    # symlink/junction 展开
    core = tmp_path / "core"
    core.mkdir()
    (core / "x.py").write_text("x", encoding="utf-8")
    link = tmp_path / "link"
    try:
        os.symlink(core, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        # Windows 无 symlink 权限时退回目录 junction（不依赖管理员）
        import subprocess
        _r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(core)],
                            capture_output=True, text=True)
        if _r.returncode != 0 or not os.path.exists(link):
            pytest.skip("symlink/junction 不可用")
    assert resolve_under_root(str(link / "x.py"), ["core/"], root=str(tmp_path)) is True


def test_wp8_approval_core_path_ab_and_p3_organs(monkeypatch):
    patch = {"id": "p1", "risk_level": "低", "file": "./nucleus/x.py"}
    # PATH_RESOLVE 关：旧 startswith 判定（./nucleus/x.py 不被判核心）
    monkeypatch.setattr(config, "ENABLE_M49470_PATH_RESOLVE", False)
    monkeypatch.setattr(config, "ENABLE_M49470_CORE_INCLUDE_ORGANS", False)
    ok_off, _ = AB.scope_ok(patch)
    assert ok_off is True  # 旧路径漏判核心
    # PATH_RESOLVE 开：归一后判核心
    monkeypatch.setattr(config, "ENABLE_M49470_PATH_RESOLVE", True)
    ok_on, why = AB.scope_ok(patch)
    assert ok_on is False and "核心" in why
    # P3 organs：PATH_RESOLVE 开 + CORE_INCLUDE_ORGANS 开才含 organs
    p_org = {"id": "p2", "risk_level": "低", "file": "organs/body/x.py"}
    monkeypatch.setattr(config, "ENABLE_M49470_CORE_INCLUDE_ORGANS", False)
    assert AB.scope_ok(p_org)[0] is True
    monkeypatch.setattr(config, "ENABLE_M49470_CORE_INCLUDE_ORGANS", True)
    assert AB.scope_ok(p_org)[0] is False
    # PATH_RESOLVE 关时即便 P3 开，旧判定不受影响（organs 不判核心）
    monkeypatch.setattr(config, "ENABLE_M49470_PATH_RESOLVE", False)
    assert AB.scope_ok(p_org)[0] is True
    # nucleus_evil 不判核心（新旧一致）
    monkeypatch.setattr(config, "ENABLE_M49470_CORE_INCLUDE_ORGANS", False)
    monkeypatch.setattr(config, "ENABLE_M49470_PATH_RESOLVE", True)
    assert AB.scope_ok({"id": "p3", "risk_level": "低", "file": "nucleus_evil/x.py"})[0] is True


def test_wp8_write_guard_is_production_data_path_resolve(monkeypatch):
    root = WG.project_root()
    p = os.path.join(root, "data", "x.json")
    monkeypatch.setattr(config, "ENABLE_M49470_PATH_RESOLVE", False)
    old = WG.is_production_data_path(p)
    assert old is True
    monkeypatch.setattr(config, "ENABLE_M49470_PATH_RESOLVE", True)
    assert WG.is_production_data_path(p) is True
    assert WG.is_production_data_path("./data/x.json") is True
    assert WG.is_production_data_path(os.path.join(root, "logs", "x.log")) is False
    if os.name == "nt":
        # 跨盘 fail-closed → 视为生产路径
        assert WG.is_production_data_path("C:/Windows/x.json") is True
