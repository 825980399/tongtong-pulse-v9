# -*- coding: utf-8 -*-
"""★493.474 D11：三个遗留写盘/执行入口收口测试（D11a/D11b/D11c，全部 tmp_path/内存）。"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.evolution import PatchAutoApprover as PAA
from organs.immune import PulseWhiteCell as WC_MOD
from organs.immune.PulseWhiteCell import PulseWhiteCell


def _dirname_stub(root):
    _orig = os.path.dirname
    _n = {"i": 0}

    def _fake(p):
        _n["i"] += 1
        return str(root) if _n["i"] <= 3 else _orig(p)

    return _fake


def test_d11a_patch_auto_approver_write_gate(tmp_path, monkeypatch, caplog):
    assert getattr(config, "ENABLE_M49474_PATCH_AUTO_APPLY") is False
    _root = tmp_path / "repo"
    _root.mkdir()
    _src = _root / "demo.py"
    _src.write_text("VALUE = 'OLD'\n", encoding="utf-8")
    _before = _src.read_bytes()
    _mtime = _src.stat().st_mtime_ns
    monkeypatch.setattr(PAA, "_project_root", lambda: str(_root))
    _base = tmp_path / "patches"
    _patch = {
        "id": "p_d11a_1", "file": "demo.py",
        "original_code": "VALUE = 'OLD'", "modified_code": "VALUE = 'NEW'",
        "risk_level": "低", "confidence": "high", "verified": True,
        "trust_score": 80, "generated_at": time.time() - 30 * 3600,
    }
    _mgr = PAA.PatchAutoApprover(base_dir=str(_base))
    _mgr._pending_path = str(_base / "pending_patches.json")
    Path(_mgr._pending_path).write_text(json.dumps([_patch], ensure_ascii=False),
                                        encoding="utf-8")
    _dec, _reason = _mgr.classify(_patch)
    assert _dec == PAA.DECISION_APPROVE, _reason
    # 默认关：apply_patch 直接拒绝且不触碰源码
    with caplog.at_level(logging.WARNING):
        assert _mgr.apply_patch(_patch) is False
    assert any("ENABLE_M49474_PATCH_AUTO_APPLY=False" in (r.getMessage() or "")
               for r in caplog.records)
    assert _src.read_bytes() == _before and _src.stat().st_mtime_ns == _mtime
    # scan_pending(False) 只读裁决保留
    _ro = _mgr.scan_pending(apply_approved=False)
    assert _ro["total"] == 1 and _ro["auto_approved"] == 1
    assert _src.read_bytes() == _before
    # prune_pending 只读/清理入口保留可用
    _pr = _mgr.prune_pending(dry_run=True)
    assert _pr["remaining"] == 1 and _src.read_bytes() == _before
    # scan_pending(True) 写盘路径在默认关时拒绝 + 明确拒绝原因
    _rw = _mgr.scan_pending(apply_approved=True)
    _d0 = _rw["detail"][0]
    assert _rw["auto_approved"] == 1 and _d0["applied"] is False
    assert "ENABLE_M49474_PATCH_AUTO_APPLY=False" in _d0["reason"]
    assert "写盘拒绝" in _d0.get("apply_blocked_reason", "")
    assert _src.read_bytes() == _before and _src.stat().st_mtime_ns == _mtime
    # 显式开测试开关：仅 tmp 源码可被旧写盘路径替换
    monkeypatch.setattr(config, "ENABLE_M49474_PATCH_AUTO_APPLY", True)
    _rw2 = _mgr.scan_pending(apply_approved=True)
    assert _rw2["detail"][0]["applied"] is True
    assert "NEW" in _src.read_text(encoding="utf-8")


def test_d11b_white_cell_write_gate_and_readonly_scan(tmp_path, monkeypatch):
    assert getattr(config, "ENABLE_M49474_WHITE_CELL_APPLY") is False
    _td = tmp_path / "wc"
    _td.mkdir()
    _target = _td / "target_mod.py"
    _src_text = (
        "class A:\n"
        "    def __init__(self):\n"
        "        SENSITIVE_BODY_MARKER = 1\n"
        "\n"
        "    def foo(self):\n"
        "        pass\n"
    )
    _target.write_text(_src_text, encoding="utf-8")
    _before = _target.read_bytes()
    _mtime = _target.stat().st_mtime_ns
    _wc = PulseWhiteCell()
    _logs = []
    _wc._log = lambda lvl, msg: _logs.append(str(msg))
    _patch = {"id": "wc_p1", "type": "attribute_initialization",
              "file": "target_mod.py", "attribute": "x", "default_value": "1"}
    _wc._pending_patches = [dict(_patch)]
    # 只读接口可用
    assert len(_wc.get_pending_patches()) == 1
    assert isinstance(_wc.get_stats(), dict)
    # 默认关：apply_patch 与内部写盘入口均拒绝，源码字节/mtime 不变
    _r0 = _wc.apply_patch("wc_p1")
    assert _r0["success"] is False
    assert _r0.get("blocked_reason") == "white_cell_apply_disabled"
    assert "ENABLE_M49474_WHITE_CELL_APPLY=False" in _r0["error"]
    assert _wc.get_pending_patches()[0].get("status") != "applied"
    with mock.patch.object(WC_MOD.os.path, "dirname",
                           side_effect=_dirname_stub(_td)):
        _r1 = _wc._apply_attribute_init_patch(dict(_patch))
    assert _r1["success"] is False and _r1.get("blocked_reason") == "white_cell_apply_disabled"
    assert _target.read_bytes() == _before
    assert _target.stat().st_mtime_ns == _mtime
    # 拒绝日志不含代码正文/敏感正文标记
    assert _logs, "拒绝应写结构化日志"
    _joined = "\n".join(_logs)
    assert "white_cell_apply_disabled" in _joined
    assert "SENSITIVE_BODY_MARKER" not in _joined
    # 显式开测试开关：仅 tmp 源文件走旧写盘路径
    monkeypatch.setattr(config, "ENABLE_M49474_WHITE_CELL_APPLY", True)
    with mock.patch.object(WC_MOD.os.path, "dirname",
                           side_effect=_dirname_stub(_td)):
        _r2 = _wc._apply_attribute_init_patch(dict(_patch))
    assert _r2["success"] is True
    assert "self.x = 1" in _target.read_text(encoding="utf-8")


def test_d11c_script_executor_observe_counts_and_switch_off(tmp_path, monkeypatch):
    assert getattr(config, "ENABLE_M49474_SCRIPT_OBSERVE") is True
    import importlib
    se_mod = importlib.import_module("nucleus.review.ScriptExecutor")

    _fake_state = {"rc": 0, "calls": 0}

    def _fake_exec(code, **_kw):
        _fake_state["calls"] += 1
        return SimpleNamespace(returncode=_fake_state["rc"], stdout="",
                               stderr="", limit_hit=None)

    monkeypatch.setattr(se_mod, "execute_code_in_subprocess", _fake_exec)
    _exe = se_mod.ScriptExecutor(script_library_dir=str(tmp_path / "scripts"))
    _obs_keys = {"enabled", "total_calls", "success_calls", "failed_calls", "last_call_ts"}
    _marker = "UNIQUE_CMD_SECRET_493474"
    # 成功/失败/验证失败均计数
    assert _exe.execute(f"x = '{_marker}'\nprint(x)").success is True
    _fake_state["rc"] = 2
    assert _exe.execute("y = 2\n").success is False
    _fake_state["rc"] = 0
    assert _exe.execute("def broken(").success is False  # 校验失败
    _st = _exe.get_stats()["script_observe"]
    assert set(_st.keys()) == _obs_keys
    assert _st["enabled"] is True
    assert _st["total_calls"] == 3
    assert _st["success_calls"] == 1
    assert _st["failed_calls"] == 2
    assert _st["last_call_ts"] > 0
    assert _marker not in json.dumps(_st) and "print(" not in json.dumps(_st)
    # 并发线程计数不丢
    _exe2 = se_mod.ScriptExecutor(script_library_dir=str(tmp_path / "scripts2"))
    _threads = []
    _errors = []

    def _worker():
        try:
            for _i in range(4):
                _exe2.execute("a = 1\n")
        except Exception as _e:  # noqa: BLE001
            _errors.append(_e)

    for _ in range(8):
        _t = threading.Thread(target=_worker)
        _t.start()
        _threads.append(_t)
    for _t in _threads:
        _t.join()
    assert not _errors
    _st2 = _exe2.get_stats()["script_observe"]
    assert _st2["total_calls"] == 32
    assert _st2["success_calls"] == 32 and _st2["failed_calls"] == 0
    # 开关关：零埋点
    monkeypatch.setattr(config, "ENABLE_M49474_SCRIPT_OBSERVE", False)
    _exe3 = se_mod.ScriptExecutor(script_library_dir=str(tmp_path / "scripts3"))
    assert _exe3.execute("z = 3\n").success is True
    _st3 = _exe3.get_stats()["script_observe"]
    assert _st3["enabled"] is False
    assert _st3["total_calls"] == 0 and _st3["success_calls"] == 0
    assert _st3["failed_calls"] == 0 and _st3["last_call_ts"] == 0.0
