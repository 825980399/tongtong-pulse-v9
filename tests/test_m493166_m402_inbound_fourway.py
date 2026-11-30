# -*- coding: utf-8 -*-
"""★493.166：m402 入站四类分账（5 条，读真字典断言）。

分账形态（164 把 13 条塞进一个桶是过渡口径，本批拆回各自位置）：
  · dynamic_unresolved 3 —— controller.*：动态发射源已定位（`return event_type`）但静态不可解
  · deprecated         1 —— qica.classify：const.py 注释命中 `不再使用`
  · inbound_contract   9 —— 其余入站事件：只有 `on_pulse` 接收声明
`orphan_consumer` 仍为 0。
"""
from __future__ import annotations

import collections
import io
import json
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_DICT = os.path.join(_ROOT, "data", "contracts", "event_dictionary.json")

_DYN = {"controller.launch_app", "controller.list_directory", "controller.read_file"}
_INBOUND = {"heart.task.register", "persona.update", "system.start_service",
            "device.allocate", "eyes.search", "hands.execute", "persona.query",
            "sensor.camera.frame", "system.health_check"}


def _load():
    with io.open(_DICT, encoding="utf-8") as _f:
        return json.load(_f)


@unittest.skipUnless(os.path.exists(_DICT), "字典未生成（gitignored），跳过")
class TestM493166FourWay(unittest.TestCase):
    def test_01_dynamic_unresolved_is_three_controllers(self):
        """dynamic_unresolved 恰好 3 条 controller，且与机械判据一致。"""
        _nb = _load()["never_emitted_breakdown"]
        _dyn = set(_nb["dynamic_unresolved"])
        self.assertEqual(_dyn, _DYN)
        self.assertEqual(len(_nb["dynamic_unresolved"]), 3)

    def test_02_inbound_only_is_nine(self):
        """inbound_only 恰好 9 条（外部入口待裁定的入站契约）。"""
        _nb = _load()["never_emitted_breakdown"]
        self.assertEqual(set(_nb["inbound_only"]), _INBOUND)
        self.assertEqual(len(_nb["inbound_only"]), 9)

    def test_03_deprecated_has_qica_and_inference(self):
        """deprecated = {inference.execute（既有退役）, qica.classify（注释触发）}。"""
        _dep = _load()["never_emitted_breakdown"]["deprecated"]
        self.assertIn("qica.classify", _dep)
        self.assertIn("inference.execute", _dep)
        self.assertEqual(len(_dep), 2)

    def test_04_evidence_items_have_kind(self):
        """inbound_evidence.items 13 条全有 kind，分布 3/1/9。"""
        _items = _load()["inbound_evidence"]["items"]
        self.assertEqual(len(_items), 13)
        for _ev, _v in _items.items():
            self.assertIn("kind", _v, _ev)
            self.assertIn(_v["kind"],
                          ("dynamic_unresolved", "deprecated", "inbound_contract"))
        _c = collections.Counter(_v["kind"] for _v in _items.values())
        self.assertEqual(_c["dynamic_unresolved"], 3)
        self.assertEqual(_c["deprecated"], 1)
        self.assertEqual(_c["inbound_contract"], 9)

    def test_05_orphan_zero_and_counts(self):
        """orphan_consumer 为空；counts 六键齐全且 dynamic_unresolved=3。"""
        _nb = _load()["never_emitted_breakdown"]
        self.assertEqual(_nb["orphan_consumer"], [])
        for _k in ("orphan_consumer", "dynamic_unresolved", "inbound_only",
                   "deprecated", "wildcard_only", "reserved"):
            self.assertIn(_k, _nb["counts"], _k)
        self.assertEqual(_nb["counts"]["dynamic_unresolved"], 3)
        self.assertEqual(_nb["counts"]["inbound_only"], 9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
