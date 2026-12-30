# -*- coding: utf-8 -*-
"""★493.128：静默 P0 安全五处 + BaseException 收窄 —— 6 例。

每刀一例；白细胞/ContextSnapshot 用 tmp 文件，**不碰仓库真源码**。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.data import write_guard as _WG
from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
from nucleus.subprocess_drain import get_redact_error_count, redact_line
from organs.immune import PulseWhiteCell as _WC_MOD
from organs.immune.PulseWhiteCell import PulseWhiteCell

#: 白细胞 tmp 源码：必须含第二个方法（`_init_pattern` 的 lookahead 要求）
_TMP_SRC = ("class A:\n"
            "    def __init__(self):\n"
            "        pass\n"
            "\n"
            "    def foo(self):\n"
            "        pass\n")


def _dirname_stub(root):
    """只让前三层 dirname 返回 tmp 根（`_project_root` 恰好三次嵌套），之后还原。"""
    _orig = os.path.dirname
    _n = {"i": 0}

    def _fake(p):
        _n["i"] += 1
        return root if _n["i"] <= 3 else _orig(p)

    return _fake


class TestM493128SilentP0(unittest.TestCase):
    # ---------- 刀1：write_guard fail-closed ----------
    def test_01_write_guard_fails_closed(self):
        _before = _WG.get_guard_error_count()
        with mock.patch.object(_WG, "reject_write",
                               side_effect=RuntimeError("guard boom")):
            with mock.patch.object(config, "ENABLE_WRITE_GUARD_FAIL_CLOSED",
                                   True, create=True):
                self.assertFalse(_WG.guard_write("C:/x/y.json"),
                                 "守卫自身异常 ⇒ fail-closed（拒写）")
            with mock.patch.object(config, "ENABLE_WRITE_GUARD_FAIL_CLOSED",
                                   False, create=True):
                self.assertTrue(_WG.guard_write("C:/x/y.json"),
                                "开关 False ⇒ 回退 fail-open（放行）")
        self.assertEqual(_WG.get_guard_error_count() - _before, 2)

    # ---------- 刀2：裁决异常 ⇒ blocked ----------
    def test_02_whitecell_adjudicate_error_blocks(self):
        with tempfile.TemporaryDirectory() as _td:
            _p = Path(_td) / "target_mod.py"
            _p.write_text(_TMP_SRC, encoding="utf-8")
            _before = _p.read_bytes()
            _o = PulseWhiteCell()
            _core = mock.MagicMock()
            _core.adjudicate.side_effect = RuntimeError("adjudicate boom")
            _o.set_sandbox_core(_core)
            with mock.patch.object(_WC_MOD.os.path, "dirname",
                                   side_effect=_dirname_stub(_td)), \
                    mock.patch.object(config, "ENABLE_SANDBOX_ADJUDICATE_WIRE",
                                      True, create=True), \
                    mock.patch.object(config, "ENABLE_M49474_WHITE_CELL_APPLY",
                                      True, create=True):
                _r = _o._apply_attribute_init_patch({
                    "file": "target_mod.py", "attribute": "z",
                    "default_value": "1"})
            self.assertFalse(_r["success"])
            self.assertIn("adjudicate_error", _r["error"])
            self.assertEqual(_p.read_bytes(), _before, "被拒时文件不得变")

    # ---------- 刀3：先编译后写盘 ----------
    def test_03_whitecell_compile_before_write(self):
        with tempfile.TemporaryDirectory() as _td:
            _p = Path(_td) / "target_mod.py"
            _p.write_text(_TMP_SRC, encoding="utf-8")
            _before = _p.read_bytes()
            _mtime = _p.stat().st_mtime_ns
            _o = PulseWhiteCell()
            # 开关关 ⇒ 不进裁决；patch 内存内容为语法错误
            with mock.patch.object(_WC_MOD.os.path, "dirname",
                                   side_effect=_dirname_stub(_td)), \
                    mock.patch.object(config, "ENABLE_SANDBOX_ADJUDICATE_WIRE",
                                      False, create=True), \
                    mock.patch.object(config, "ENABLE_M49474_WHITE_CELL_APPLY",
                                      True, create=True):
                _r = _o._apply_attribute_init_patch({
                    "file": "target_mod.py",
                    "attribute": "bad", "default_value": "("})
            # `default_value="("` 拼出 `self.bad = (` ⇒ 括号未闭合 ⇒ 必然 SyntaxError
            self.assertFalse(_r["success"], _r)
            self.assertIn("未写盘", _r.get("error", ""))
            self.assertEqual(_p.read_bytes(), _before,
                             "语法错误时文件必须一字节不变")

    # ---------- 刀4：ContextSnapshot 损坏可观测 ----------
    def test_04_context_snapshot_corrupt_flag(self):
        with tempfile.TemporaryDirectory() as _td:
            _cs = ContextSnapshot(base_dir=_td)
            _bad = os.path.join(_td, "bad.json")
            with open(_bad, "w", encoding="utf-8") as _f:
                _f.write("{not-json")
            self.assertEqual(_cs._load_json_safe(_bad, {}), {})
            self.assertTrue(_cs._last_load_corrupt, "损坏必须打标")

            _cs2 = ContextSnapshot(base_dir=_td)
            self.assertEqual(_cs2._load_json_safe(os.path.join(_td, "nope.json"), {}), {})
            self.assertFalse(_cs2._last_load_corrupt, "不存在 ≠ 损坏")

            _ok = os.path.join(_td, "ok.json")
            with open(_ok, "w", encoding="utf-8") as _f:
                json.dump({"a": 1}, _f)
            _cs3 = ContextSnapshot(base_dir=_td)
            self.assertEqual(_cs3._load_json_safe(_ok, {}), {"a": 1})
            self.assertFalse(_cs3._last_load_corrupt)

    # ---------- 刀5：脱敏失败不回原文 ----------
    def test_05_redact_failure_never_returns_raw(self):
        _before = get_redact_error_count()
        _raw = "password=SECRET123456"
        _bad_rules = [(object(), "[X]")]          # object() 没有 .subn ⇒ 触发 except
        with mock.patch("nucleus.subprocess_drain._REDACT_RULES", _bad_rules):
            _out, _n = redact_line(_raw)
        self.assertEqual(_out, "[REDACTED:redact_error]")
        self.assertEqual(_n, 1)
        self.assertNotIn("SECRET", _out)
        self.assertEqual(get_redact_error_count() - _before, 1)

    # ---------- 刀6：BaseException 收窄 ----------
    def test_06_baseexception_narrowed(self):
        _changed = [("config.py", 5226), ("nucleus/thread_guard.py", 202),
                    ("organs/body/PulseHeart.py", 558),
                    ("organs/motor/PulseLegs.py", 1148)]
        for _rel, _ln in _changed:
            with open(os.path.join(_ROOT, _rel), encoding="utf-8") as _f:
                _lines = _f.read().splitlines()
            _seg = "\n".join(_lines[max(0, _ln - 3):_ln + 1])
            self.assertNotIn("except BaseException", _seg, f"{_rel}:{_ln}")
        _kept = [("nucleus/field/InfoField.py", 1512),
                 ("nucleus/reasoning/evolution_worker.py", 191)]
        for _rel, _ln in _kept:
            with open(os.path.join(_ROOT, _rel), encoding="utf-8") as _f:
                _lines = _f.read().splitlines()
            _seg = "\n".join(_lines[max(0, _ln - 3):_ln + 1])
            self.assertIn("except BaseException", _seg, f"{_rel}:{_ln} 应保留")


if __name__ == "__main__":
    unittest.main(verbosity=2)
