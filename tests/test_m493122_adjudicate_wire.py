# -*- coding: utf-8 -*-
"""★493.122 刀5：M-2 安全闸三器官接电 —— 13 例。

红线：**真实例化**（禁 `object.__new__`）；开关用
`mock.patch.object(config, "ENABLE_SANDBOX_ADJUDICATE_WIRE", ...)` 控；
每个器官都挂 `mock.patch.object(organ, "_emit")` 收事件。

诚实边界：开关默认 False ⇒ 三器官行为与今天逐字节一致；True 时拦截依据
只有 `ETHICS_CONFIG['forbidden_keywords']`（伦理词），**不是**"危险代码"。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from nucleus.const import SecurityEvent  # noqa: E402
from nucleus.security.SandboxCore import SandboxCore  # noqa: E402
from organs.immune import PulseWhiteCell as _WC_MOD  # noqa: E402
from organs.immune.PulseSkin import PulseSkin  # noqa: E402
from organs.immune.PulseWhiteCell import PulseWhiteCell  # noqa: E402
from organs.motor.PulseCodeSandbox import PulseCodeSandbox  # noqa: E402


def _core(verdict="passed", reason=""):
    _c = mock.MagicMock()
    _c.adjudicate.return_value = {"verdict": verdict, "level": "L2",
                                  "reason": reason, "threat_score": 0.0}
    return _c


def _switch(value):
    import contextlib as _cl
    _st = _cl.ExitStack()
    _st.enter_context(mock.patch.object(config, "ENABLE_SANDBOX_ADJUDICATE_WIRE",
                                        value, create=True))
    # ★493.474 适配：旧白细胞写盘/裁决用例显式打开新写盘开关（仅测试对照，不改生产默认）
    _st.enter_context(mock.patch.object(config, "ENABLE_M49474_WHITE_CELL_APPLY",
                                        True, create=True))
    return _st


def _confirm_token(code: str) -> str:
    """★493.466 A189-1：测试用本地确认令牌（等价交互式人工确认；不改变判据）。"""
    from nucleus.security.execution_confirmation import issue_local_confirmation
    return issue_local_confirmation(code, channel="local_cli", interactive=True) or ""


#: 白细胞测试用的最小源码。
#  ★`_init_pattern` 的 lookahead 是 `(?=\n    def |\nclass )` ⇒ 文件里**必须**在
#    `__init__` 之后还有另一个方法/类，否则 `search` 返回 None（"未找到__init__方法"）。
_TMP_SRC = (
    "class A:\n"
    "    def __init__(self):\n"
    "        pass\n"
    "\n"
    "    def foo(self):\n"
    "        pass\n"
)


def _dirname_stub(root):
    """只让**前三层** `dirname` 返回 tmp 根（`_project_root` 恰好三次嵌套），
    之后交还原函数 —— 否则 `py_compile.compile` 内部的 `dirname` 也会被劫持，
    导致 `__pycache__` 路径错、`success` 恒 False。"""
    _orig = os.path.dirname
    _n = {"i": 0}

    def _fake(p):
        _n["i"] += 1
        return root if _n["i"] <= 3 else _orig(p)

    return _fake


class TestM493122Wire(unittest.TestCase):
    """13 例（任务书 §七）。"""

    # ---------- 1. 开关默认关 ----------
    def test_01_config_switch_default_false(self):
        self.assertIs(config.ENABLE_SANDBOX_ADJUDICATE_WIRE, False)

    # ---------- 2. 沙箱：关态零调用 ----------
    def test_02_sandbox_off_zero_call(self):
        _o = PulseCodeSandbox()
        _c = _core()
        _o.set_sandbox_core(_c)
        with _switch(False):
            _r = _o._execute_code("print(1)", "python", "u", "t1",
                                  confirm_token=_confirm_token("print(1)"))
        self.assertEqual(_c.adjudicate.call_count, 0)
        self.assertTrue(_r["success"])

    # ---------- 3. 沙箱：开 + passed ----------
    def test_03_sandbox_on_passed_calls_once(self):
        _o = PulseCodeSandbox()
        _c = _core()
        _o.set_sandbox_core(_c)
        with _switch(True):
            _r = _o._execute_code("print(1)", "python", "u", "t2",
                                  confirm_token=_confirm_token("print(1)"))
        self.assertEqual(_c.adjudicate.call_count, 1)
        self.assertEqual(_c.adjudicate.call_args[0][0], "print(1)")
        self.assertTrue(_r["success"])

    # ---------- 4. 沙箱：开 + blocked ----------
    def test_04_sandbox_on_blocked_denies(self):
        _o = PulseCodeSandbox()
        _c = _core("blocked", "包含禁止内容: 造枪")
        _o.set_sandbox_core(_c)
        _marker = Path(tempfile.mkdtemp()) / "m493122_sb_marker.txt"
        _code = f"open(r'{_marker}', 'w').write('x')"
        with mock.patch.object(_o, "_emit") as _emit:
            with _switch(True):
                _r = _o._execute_code(_code, "python", "u", "t3",
                                      confirm_token=_confirm_token(_code))
        self.assertFalse(_r["success"])
        self.assertEqual(_r["error_type"], "adjudicate_denied")
        self.assertIn("伦理裁决拒绝", _r["error"])
        self.assertEqual(_o._blocked_count, 1)
        self.assertEqual(_o._total_executions, 1)
        _evs = [c.args[0] for c in _emit.call_args_list if c.args]
        self.assertIn(SecurityEvent.BLOCKED, _evs)
        self.assertFalse(_marker.exists(), "被拒时不得执行代码（副作用文件不应存在）")

    # ---------- 5. 沙箱：core=None 跳过 ----------
    def test_05_sandbox_core_none_skips(self):
        _o = PulseCodeSandbox()
        _o.sandbox_core = None
        with _switch(True):
            _r = _o._execute_code("print(1)", "python", "u", "t4",
                                  confirm_token=_confirm_token("print(1)"))
        self.assertTrue(_r["success"])

    # ---------- 6. 皮肤：关态零调用 + 原行为 ----------
    def test_06_skin_off_zero_call_and_behavior(self):
        _o = PulseSkin()
        _c = _core()
        _o.set_sandbox_core(_c)
        with mock.patch.object(_o, "_emit"):
            with _switch(False):
                _r = _o._on_review_patch({"code": "x = 1", "patch_name": "p1"})
        self.assertEqual(_c.adjudicate.call_count, 0)
        self.assertEqual(_o._review_count, 1)
        # 实测正常返回是 "passed"（任务书写的 "approved" 与代码不符，以实测为准）
        self.assertEqual(_r["status"], "passed")

    # ---------- 7. 皮肤：开 + blocked ----------
    def test_07_skin_on_blocked(self):
        _o = PulseSkin()
        _c = _core("blocked", "包含禁止内容: 造枪")
        _o.set_sandbox_core(_c)
        with mock.patch.object(_o, "_emit") as _emit:
            with _switch(True):
                _r = _o._on_review_patch({"code": "x = 1", "patch_name": "p2"})
        self.assertEqual(_r["status"], "blocked")
        self.assertIn("伦理裁决", _r["reason"])
        self.assertEqual(_o._blocked_count, 1)
        _evs = [c.args[0] for c in _emit.call_args_list if c.args]
        self.assertIn(SecurityEvent.BLOCKED, _evs)

    # ---------- 8. 皮肤：开 + passed，第二道闸仍生效 ----------
    def test_08_skin_on_passed_second_gate_still_blocks(self):
        _o = PulseSkin()
        _o.set_sandbox_core(_core("passed"))
        with mock.patch.object(_o, "_emit"):
            with _switch(True):
                _r = _o._on_review_patch({"code": "rm -rf /", "patch_name": "p3"})
        self.assertEqual(_r["status"], "blocked")
        self.assertIn("包含危险操作", _r["reason"])

    # ---------- 9. 白细胞：关态正常写盘 ----------
    def test_09_whitecell_off_writes_normally(self):
        with tempfile.TemporaryDirectory() as _td:
            _p = Path(_td) / "target_mod.py"
            _p.write_text(_TMP_SRC, encoding="utf-8")
            _o = PulseWhiteCell()
            _c = _core()
            _o.set_sandbox_core(_c)
            with mock.patch.object(_WC_MOD.os.path, "dirname",
                                   side_effect=_dirname_stub(_td)):
                with _switch(False):
                    _r = _o._apply_attribute_init_patch({
                        "file": "target_mod.py", "attribute": "x",
                        "default_value": "1"})
            self.assertEqual(_c.adjudicate.call_count, 0)
            self.assertTrue(_r["success"])
            self.assertIn("self.x = 1", _p.read_text(encoding="utf-8"))

    # ---------- 10. 白细胞：开 + blocked，文件不动 ----------
    def test_10_whitecell_on_blocked_file_untouched(self):
        with tempfile.TemporaryDirectory() as _td:
            _p = Path(_td) / "target_mod.py"
            _p.write_text(_TMP_SRC, encoding="utf-8")
            _before = _p.read_bytes()
            _mtime_before = _p.stat().st_mtime_ns
            _o = PulseWhiteCell()
            _o.set_sandbox_core(_core("blocked", "包含禁止内容: 造枪"))
            with mock.patch.object(_WC_MOD.os.path, "dirname",
                                   side_effect=_dirname_stub(_td)):
                with _switch(True):
                    _r = _o._apply_attribute_init_patch({
                        "file": "target_mod.py", "attribute": "x",
                        "default_value": "1"})
            self.assertFalse(_r["success"])
            self.assertIn("伦理裁决", _r["error"])
            self.assertEqual(_p.read_bytes(), _before, "被拒时文件内容必须逐字节不变")
            self.assertEqual(_p.stat().st_mtime_ns, _mtime_before, "mtime 不得变")

    # ---------- 11. 白细胞：开 + passed，正常写盘 ----------
    def test_11_whitecell_on_passed_writes(self):
        with tempfile.TemporaryDirectory() as _td:
            _p = Path(_td) / "target_mod.py"
            _p.write_text(_TMP_SRC, encoding="utf-8")
            _o = PulseWhiteCell()
            _o.set_sandbox_core(_core("passed"))
            with mock.patch.object(_WC_MOD.os.path, "dirname",
                                   side_effect=_dirname_stub(_td)):
                with _switch(True):
                    _r = _o._apply_attribute_init_patch({
                        "file": "target_mod.py", "attribute": "y",
                        "default_value": "2"})
            self.assertTrue(_r["success"])
            self.assertIn("self.y = 2", _p.read_text(encoding="utf-8"))

    # ---------- 12. adjudicate 延迟 ----------
    def test_12_adjudicate_latency_under_5ms(self):
        _core_real = SandboxCore()
        _content = ("# m493122 10KB 样本\n" + "x = 1\n" * 1600)
        _n = 100
        _t0 = time.perf_counter()
        for _ in range(_n):
            _core_real.adjudicate(_content, {"source": "latency_probe"})
        _avg_ms = (time.perf_counter() - _t0) / _n * 1000.0
        print(f"\n[493.122 例12] adjudicate 均值 = {_avg_ms:.3f} ms（内容 {len(_content)} 字符）")
        self.assertLess(_avg_ms, 5.0, f"均值 {_avg_ms:.3f}ms 超过 5ms 预算")

    # ---------- 14/15. `sandbox_core is None` 的另两条路径（Q4：三器官各一条） ----------
    def test_14_skin_core_none_skips(self):
        """皮肤：core=None ⇒ 跳过裁决、走原逻辑（不报错、不打日志）。"""
        _o = PulseSkin()
        _o.sandbox_core = None
        with mock.patch.object(_o, "_emit"):
            with _switch(True):
                _r = _o._on_review_patch({"code": "x = 1", "patch_name": "p4"})
        self.assertEqual(_r["status"], "passed")
        self.assertEqual(_o._review_count, 1)

    def test_15_whitecell_core_none_skips(self):
        """白细胞：core=None ⇒ 跳过裁决、正常写盘。"""
        with tempfile.TemporaryDirectory() as _td:
            _p = Path(_td) / "target_mod.py"
            _p.write_text(_TMP_SRC, encoding="utf-8")
            _o = PulseWhiteCell()
            _o.sandbox_core = None
            with mock.patch.object(_WC_MOD.os.path, "dirname",
                                   side_effect=_dirname_stub(_td)):
                with _switch(True):
                    _r = _o._apply_attribute_init_patch({
                        "file": "target_mod.py", "attribute": "z",
                        "default_value": "3"})
            self.assertTrue(_r["success"])
            self.assertIn("self.z = 3", _p.read_text(encoding="utf-8"))

    # ---------- 13. 三器官共享同一 core ----------
    def test_13_three_organs_share_injected_core(self):
        _core_shared = _core()
        _sb = PulseCodeSandbox()
        _sk = PulseSkin()
        _wc = PulseWhiteCell()
        for _o in (_sb, _sk, _wc):
            _o.set_sandbox_core(_core_shared)
        self.assertIs(_sb.sandbox_core, _core_shared)
        self.assertIs(_sk.sandbox_core, _core_shared)
        self.assertIs(_wc.sandbox_core, _core_shared)


if __name__ == "__main__":
    unittest.main(verbosity=2)
