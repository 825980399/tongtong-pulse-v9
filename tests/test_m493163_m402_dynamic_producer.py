# -*- coding: utf-8 -*-
"""★493.163：m402 动态 producer 识别（同函数局部变量承载）5 条。

背景：`PulseProprioception:415-416` 的真实形态是
    `_ev = SystemEvent.DEVICE_ATTACHED if _on else SystemEvent.DEVICE_DETACHED`
    `self._emit(_ev, {...})`
162 只识别「常量引用 + dict 字面量」，变量承载一律计入 `dynamic_event(Name)`
⇒ `hardware.device.attached/detached` 被误判假孤儿。

本批只做**同函数 1 层**：赋值表按函数隔离、函数退出失效、右值仍是
Name/Call/Subscript 不追（`controller.*` 就是跨函数返回 dict，故意不追）。
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_DICT = os.path.join(_ROOT, "data", "contracts", "event_dictionary.json")


def _load_m402():
    _p = os.path.join(_ROOT, "tools", "m402_build_event_dictionary.py")
    _spec = importlib.util.spec_from_file_location("m402_tool_for_test_493163", _p)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


def _scan(files: dict) -> dict:
    """把 {相对文件名: 源码} 落到临时目录，返回 scan_emits 的 by_key。"""
    _td = tempfile.mkdtemp(prefix="m493163_")
    for _name, _src in files.items():
        with open(os.path.join(_td, _name), "w", encoding="utf-8") as _f:
            _f.write(_src)
    return _load_m402().scan_emits(_td)


class TestM493163DynamicProducer(unittest.TestCase):
    # ---------- 刀3-① ----------
    def test_01_local_var_assign_is_producer(self):
        """`_ev = SystemEvent.TIME_TICK` + `self._emit(_ev)` ⇒ producer 非空。"""
        _bk = _scan({"probe.py":
                     "from nucleus.const import SystemEvent\n"
                     "def on_tick(self):\n"
                     "    _ev = SystemEvent.TIME_TICK\n"
                     "    self._emit(_ev, {'x': 1})\n"})["by_key"]
        _rec = _bk.get(("REF", "SystemEvent.TIME_TICK"))
        self.assertIsNotNone(_rec, "赋值表没把局部变量解析成事件")
        self.assertEqual(_rec["producers"], ["probe.py"])
        self.assertEqual(_rec["sites"], 1)

    # ---------- 刀3-①（真实形态：三元） ----------
    def test_02_ternary_assign_both_branches(self):
        """三元两侧都是常量引用 ⇒ 两条事件都要记（PulseProprioception 真实形态）。"""
        _bk = _scan({"probe.py":
                     "from nucleus.const import SystemEvent\n"
                     "def on_probe(self, on):\n"
                     "    _ev = SystemEvent.DEVICE_ATTACHED if on else SystemEvent.DEVICE_DETACHED\n"
                     "    self._emit(_ev, {})\n"})["by_key"]
        self.assertIn(("REF", "SystemEvent.DEVICE_ATTACHED"), _bk)
        self.assertIn(("REF", "SystemEvent.DEVICE_DETACHED"), _bk)

    # ---------- 刀3-② ----------
    def test_03_keyword_direct_still_detected(self):
        """关键字直调不回归：`emit(event_type=QICAEvent.CLASSIFY, ...)`。"""
        _bk = _scan({"probe.py":
                     "from nucleus.const import QICAEvent\n"
                     "def run(self):\n"
                     "    self.emit(event_type=QICAEvent.CLASSIFY, payload={})\n"})["by_key"]
        self.assertIn(("REF", "QICAEvent.CLASSIFY"), _bk)

    # ---------- 刀3-③ ----------
    def test_04_no_cross_function_leak(self):
        """A 函数里赋值、B 函数里使用 ⇒ 不得记到 A 的事件上（作用域隔离）。"""
        _r = _scan({"probe.py":
                    "from nucleus.const import AgentEvent\n"
                    "def a(self):\n"
                    "    _ev = AgentEvent.TASK_EXPIRED\n"
                    "def b(self):\n"
                    "    self._emit(_ev, {})\n"})
        _bk = _r["by_key"]
        self.assertNotIn(("REF", "AgentEvent.TASK_EXPIRED"), _bk,
                         "局部变量跨函数泄漏了")
        self.assertGreaterEqual(_r["unknown"]["dynamic_event(Name)"], 1,
                                "B 里的 _ev 应留在 unknown 计数里")

    # ---------- 刀3-④ ----------
    @unittest.skipUnless(os.path.exists(_DICT), "字典未生成（gitignored），跳过")
    def test_05_real_orphans_not_swallowed(self):
        """9 条真 orphan 不得凭空消失（★493.164 起它们分账到 inbound_only）。"""
        with io.open(_DICT, encoding="utf-8") as _f:
            _nb = json.load(_f)["never_emitted_breakdown"]
        _kept = set(_nb["orphan_consumer"]) | set(_nb.get("inbound_only") or [])
        for _ev in ("device.allocate", "eyes.search", "hands.execute",
                    "heart.task.register", "persona.query", "persona.update",
                    "sensor.camera.frame", "system.health_check",
                    "system.start_service"):
            self.assertIn(_ev, _kept, f"真 orphan 被误消: {_ev}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
