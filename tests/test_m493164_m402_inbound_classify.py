# -*- coding: utf-8 -*-
"""★493.164：m402 入站事件分账 + 作用域赋值定序（5 条）。

背景：13 条 orphan 全部躺在器官 `on_pulse` 的 dispatch 分支里 ——
`if event_type == <常量>` 就是"我是这个事件的接收方"的硬声明，
零发射的正确语义是**外部入口/悬空接口待裁定**，不是"本器官欠发"。
本批把它们从 `orphan_consumer` 分账到 `inbound_only`，判据全靠结构解析，
不含任何事件名白名单。

刀3 另修：`_collect_scope_assigns` 原用 `_stack.pop()` 后序写入，
"最后一次为准"实际反向覆盖；改为按 `(lineno, col_offset)` 升序重放。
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

_CONST = '''\
class SystemEvent:
    TIME_TICK = "system.tick"
    HEALTH_CHECK = "system.health_check"

class DeviceEvent:
    ATTACH = "device.attach"
    DETACH = "device.detach"
'''

_ORGAN_INBOUND = '''\
from nucleus.const import SystemEvent


class Probe:
    def get_resonance_conditions(self):
        return [{"organ_name": "探针", "event_types": [SystemEvent.TIME_TICK],
                 "min_priority": 1}]

    def on_pulse(self, pulse):
        event_type = pulse.get("event_type", "")
        if event_type == SystemEvent.TIME_TICK:
            return {"ok": True}
        return None
'''


def _load_m402():
    _p = os.path.join(_ROOT, "tools", "m402_build_event_dictionary.py")
    _spec = importlib.util.spec_from_file_location("m402_tool_for_test_493164", _p)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


def _mk_root(files: dict) -> str:
    _td = tempfile.mkdtemp(prefix="m493164_")
    for _rel, _src in files.items():
        _p = os.path.join(_td, _rel.replace("/", os.sep))
        _d = os.path.dirname(_p)
        if _d and not os.path.isdir(_d):
            os.makedirs(_d)
        with open(_p, "w", encoding="utf-8") as _f:
            _f.write(_src)
    return _td


class TestM493164Inbound(unittest.TestCase):
    # ---------- 刀4-① ----------
    def test_01_on_pulse_dispatch_is_inbound(self):
        """on_pulse 里 `if event_type == 常量` ⇒ 落 inbound_only，不进 orphan_consumer。"""
        _root = _mk_root({"nucleus/const.py": _CONST,
                          "organs/probe.py": _ORGAN_INBOUND})
        _d = _load_m402().build_dictionary(_root)
        _nb = _d["never_emitted_breakdown"]
        self.assertIn("system.tick", _nb["inbound_only"])
        self.assertNotIn("system.tick", _nb["orphan_consumer"])
        _ev = _d["inbound_evidence"]["items"]["system.tick"]
        self.assertTrue(_ev["dispatch"])
        self.assertIn("organs/probe.py:", _ev["dispatch"][0])

    # ---------- 刀4-② ----------
    def test_02_non_on_pulse_not_inbound(self):
        """同样的 dispatch 写在 `def handle` 里 ⇒ 不认（防误分）。"""
        _root = _mk_root({"organs/probe.py":
                          "from nucleus.const import SystemEvent\n"
                          "class Probe:\n"
                          "    def handle(self, pulse):\n"
                          "        event_type = pulse.get('event_type', '')\n"
                          "        if event_type == SystemEvent.TIME_TICK:\n"
                          "            return {'ok': True}\n"})
        self.assertEqual(_load_m402()._collect_inbound_events(_root), {})

    # ---------- 刀4-③ ----------
    def test_03_nested_func_not_inbound(self):
        """dispatch 写在 on_pulse 内的嵌套函数里 ⇒ 不认（作用域不外溢）。"""
        _root = _mk_root({"organs/probe.py":
                          "from nucleus.const import SystemEvent\n"
                          "class Probe:\n"
                          "    def on_pulse(self, pulse):\n"
                          "        def _inner(event_type):\n"
                          "            if event_type == SystemEvent.TIME_TICK:\n"
                          "                return {'ok': True}\n"
                          "        return _inner(pulse.get('event_type', ''))\n"})
        self.assertEqual(_load_m402()._collect_inbound_events(_root), {})

    # ---------- 刀4-④ ----------
    def test_04_scope_assign_last_wins(self):
        """同函数两次赋值 ⇒ producer 记后者 Y，且不记前者 X。"""
        _root = _mk_root({"probe.py":
                          "from nucleus.const import DeviceEvent\n"
                          "class Probe:\n"
                          "    def run(self):\n"
                          "        _ev = DeviceEvent.ATTACH\n"
                          "        _ev = DeviceEvent.DETACH\n"
                          "        self._emit(_ev, {})\n"})
        _bk = _load_m402().scan_emits(_root)["by_key"]
        self.assertIn(("REF", "DeviceEvent.DETACH"), _bk, "后者没被记为 producer")
        self.assertNotIn(("REF", "DeviceEvent.ATTACH"), _bk, "前者被误记（反向覆盖）")

    # ---------- 刀4-⑤ ----------
    @unittest.skipUnless(os.path.exists(_DICT), "字典未生成（gitignored），跳过")
    def test_05_real_orphans_not_lost(self):
        """9 条真孤儿必须逐条出现在 inbound_only，且 orphan_consumer 已清空。"""
        with io.open(_DICT, encoding="utf-8") as _f:
            _nb = json.load(_f)["never_emitted_breakdown"]
        _inb = set(_nb["inbound_only"])
        for _ev in ("device.allocate", "eyes.search", "hands.execute",
                    "heart.task.register", "persona.query", "persona.update",
                    "sensor.camera.frame", "system.health_check",
                    "system.start_service"):
            self.assertIn(_ev, _inb, f"真孤儿 {_ev} 既不在 orphan 也不在 inbound")
        self.assertEqual(_nb["orphan_consumer"], [], "orphan 应已全部分账")


if __name__ == "__main__":
    unittest.main(verbosity=2)
