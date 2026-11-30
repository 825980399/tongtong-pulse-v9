# -*- coding: utf-8 -*-
"""★493.162 返工：L2-A 孤儿消费者源（4 条）+ 刀4 别名串类防回归（1 条）。

首交 3 条单测全跑在「自造 self_inspector 属性 + 假索引 mock」上，掩盖了三处字段错
（字符串列表按 dict 取、`self.self_inspector` 不存在、`file_path` 取成 `file`），
真跑 0 条。本文件改为**注入假索引 + 假字典**，但严格走生产的取数口径：
`events[ev]["consumers"]` + `_lookup_class_in_project()` + `methods[].line_number`。
"""
from __future__ import annotations

import builtins
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.evolution.EvolutionLoop import EvolutionLoop

_METHOD = "get_resonance_conditions"


class _FakeInspector:
    """只实现生产代码真正调用的那一个入口（懒构建+缓存的公开语义）。"""

    def __init__(self, index: dict):
        self._index = index
        self.calls = 0

    def _lookup_class_in_project(self, class_name: str):
        self.calls += 1
        return self._index.get(class_name)


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _dict_obj(orphans, events):
    return {
        "generated_at": _now_iso(),
        "never_emitted_breakdown": {"orphan_consumer": list(orphans)},
        "events": events,
    }


def _entry(file_path: str, line: int = 4639, with_method: bool = True):
    _methods = [{"name": "keep_alive", "args": "", "doc": "", "line_number": 1}]
    if with_method:
        _methods.append({"name": _METHOD, "args": "", "doc": "",
                         "line_number": line})
    return {"file_path": file_path, "methods": _methods}


def _run(dict_obj: dict, index: dict, max_issues: int = 10):
    """把方法内部读的真字典路径重定向到临时 fixture，其余全走生产逻辑。"""
    _td = tempfile.mkdtemp(prefix="m493162_")
    _p = os.path.join(_td, "event_dictionary.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(dict_obj, _f, ensure_ascii=False)

    _real_open = builtins.open

    def _opener(file, *a, **k):
        if str(file).replace("\\", "/").endswith("data/contracts/event_dictionary.json"):
            return _real_open(_p, *a, **k)
        return _real_open(file, *a, **k)

    _insp = _FakeInspector(index)
    _loop = object.__new__(EvolutionLoop)
    with mock.patch("nucleus.self_inspector.get_self_inspector", return_value=_insp), \
            mock.patch("builtins.open", _opener):
        return EvolutionLoop._discover_l2_protocol_issues(_loop, max_issues=max_issues)


class TestL2OrphanConsumer(unittest.TestCase):
    # ---------- 刀2-① ----------
    def test_01_produces_expected_and_six_fields(self):
        """2 条孤儿（consent 形态）⇒ 恰好 2 条，六要素非空且 line > 0。"""
        _d = _dict_obj(
            ["consent.propose", "consent.decide"],
            {
                "consent.propose": {"consumers": ["PatchManager"]},
                "consent.decide": {"consumers": ["PatchManager"]},
            },
        )
        _idx = {"PatchManager": _entry("nucleus/reasoning/PatchManager.py", line=4639)}
        _out = _run(_d, _idx)
        self.assertEqual(len(_out), 2, f"应产 2 条，实际 {_out}")
        _evs = {x["evidence"]["event"] for x in _out}
        self.assertEqual(_evs, {"consent.propose", "consent.decide"})
        for _x in _out:
            for _k in ("file", "method", "type", "description",
                       "severity", "evidence"):
                self.assertTrue(_x.get(_k), f"缺六要素 {_k}: {_x}")
            self.assertEqual(_x["type"], "l2_orphan_consumer")
            self.assertEqual(_x["severity"], "medium")
            self.assertEqual(_x["method"], _METHOD)
            self.assertEqual(_x["file"], "nucleus/reasoning/PatchManager.py")
            self.assertGreater(_x["line"], 0, "line 不许再填 0")
            self.assertEqual(_x["line"], 4639)
            self.assertEqual(_x["evidence"]["generated_at"], _d["generated_at"])

    # ---------- 刀2-② ----------
    def test_02_skips_dynamic_and_scheduled(self):
        """time.tick / system.* / scheduled_by 非空 ⇒ 全部 0 条。"""
        _d = _dict_obj(
            ["time.tick", "system.health_check", "agent.task.expired"],
            {
                "time.tick": {"consumers": ["TimeCore"]},
                "system.health_check": {"consumers": ["SysMgr"]},
                "agent.task.expired": {"consumers": ["TaskScheduler"],
                                       "scheduled_by": "agent_task_table"},
            },
        )
        _idx = {_k: _entry("nucleus/%s.py" % _k) for _k in
                ("TimeCore", "SysMgr", "TaskScheduler")}
        _out = _run(_d, _idx)
        self.assertEqual(_out, [], f"动态/定时孤儿不该产出，实际 {_out}")

    # ---------- 刀2-③ ----------
    def test_03_normalize_keeps_fields(self):
        """_normalize_issue 之后 file/method/type 三个键仍保留。"""
        _raw = {
            "file": "nucleus/foo.py",
            "method": _METHOD,
            "type": "l2_orphan_consumer",
            "description": "x",
            "severity": "medium",
            "line": 42,
        }
        _n = EvolutionLoop._normalize_issue(_raw)
        self.assertEqual(_n["file"], "nucleus/foo.py")
        self.assertEqual(_n["method"], _METHOD)
        self.assertEqual(_n["type"], "l2_orphan_consumer")

    # ---------- 刀2-④ ----------
    def test_04_rejects_backup_path(self):
        """索引指向 .bak / docs / 历史备份归档 ⇒ 该条被过滤；正常路径不受影响。"""
        _d = _dict_obj(
            ["ev.backup", "ev.good"],
            {
                "ev.backup": {"consumers": ["Ghost"]},
                "ev.good": {"consumers": ["Real"]},
            },
        )
        _idx = {
            "Ghost": _entry(
                "docs/台账/历史备份归档/.bak_batch347_PulseController.py"),
            "Real": _entry("organs/motor/PulseController.py", line=5292),
        }
        _out = _run(_d, _idx)
        self.assertEqual(len(_out), 1, f"备份路径应被滤掉，实际 {_out}")
        _f = _out[0]["file"].replace("\\", "/")
        self.assertNotIn("/docs/", _f)
        self.assertNotIn(".bak", _f)
        self.assertNotIn("历史备份归档", _f)
        self.assertEqual(_out[0]["evidence"]["event"], "ev.good")

    def test_05_missing_method_is_not_half_issued(self):
        """类在索引里但没有 get_resonance_conditions ⇒ 六要素不齐，跳过不凑数。"""
        _d = _dict_obj(["ev.nomethod"], {"ev.nomethod": {"consumers": ["NoM"]}})
        _out = _run(_d, {"NoM": _entry("nucleus/no_m.py", with_method=False)})
        self.assertEqual(_out, [], f"缺方法不应产出，实际 {_out}")


def _load_m402():
    _p = os.path.join(_ROOT, "tools", "m402_build_event_dictionary.py")
    _spec = importlib.util.spec_from_file_location("m402_tool_for_test_493162", _p)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


class TestImportAliasIsolation(unittest.TestCase):
    """★493.162 返工刀4：别名表必须逐文件清空，不能跨文件串类。"""

    def test_06_alias_not_leaked_across_files(self):
        _m402 = _load_m402()
        _td = tempfile.mkdtemp(prefix="m402_alias_")
        with open(os.path.join(_td, "a_mod.py"), "w", encoding="utf-8") as _f:
            _f.write("from pkg.alpha import Alpha as _A\n"
                     "def run(self):\n    self.emit(_A.ONE)\n")
        with open(os.path.join(_td, "b_mod.py"), "w", encoding="utf-8") as _f:
            _f.write("from pkg.beta import Beta as _A\n"
                     "def run(self):\n    self.emit(_A.ONE)\n")
        _scan = _m402.scan_emits(_td)["by_key"]
        _keys = set(_scan)
        self.assertIn(("REF", "Alpha.ONE"), _keys,
                      f"a_mod.py 的事件没识别到，实际 {_keys}")
        self.assertIn(("REF", "Beta.ONE"), _keys,
                      f"b_mod.py 的别名被串成别的类，实际 {_keys}")
        self.assertEqual(_scan[("REF", "Alpha.ONE")]["producers"], ["a_mod.py"])
        self.assertEqual(_scan[("REF", "Beta.ONE")]["producers"], ["b_mod.py"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
