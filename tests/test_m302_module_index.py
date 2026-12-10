# -*- coding: utf-8 -*-
"""★493.302 刀1：模块名归一（模块→类 / 模块→模块级函数），器官语义不变。"""
from __future__ import annotations

import nucleus.self_inspector as si


def _ins():
    ins = si.get_self_inspector()
    ins._lookup_class_in_project("Config")   # 触发一次类索引+模块索引构建
    return ins


def test_302_module_indexes_built_once():
    ins = _ins()
    assert ins._module_class_index is not None and len(ins._module_class_index) > 500
    assert ins._module_func_index is not None and len(ins._module_func_index) > 500
    assert ins._module_file_index is not None


def test_302_module_class_resolution():
    ins = _ins()
    r = ins.get_method_body("publishers", "bus_enabled")
    assert r is not None and r.get("resolved_from_module") == "publishers"


def test_302_module_level_function_resolution():
    ins = _ins()
    r = ins.get_method_body("SafeEvolutionExecutor", "_m438_strict_verify_on")
    assert r is not None and r.get("resolved_from_module") == "SafeEvolutionExecutor"


def test_302_organ_semantics_unchanged():
    ins = _ins()
    organs = ins._scan_all_organs()
    assert len(organs) == 66
    for name in organs:
        assert "." not in name and "/" not in name


def test_302_idempotent():
    ins = _ins()
    a = ins.get_method_body("publishers", "bus_enabled")
    b = ins.get_method_body("publishers", "bus_enabled")
    assert (a or {}).get("line_number") == (b or {}).get("line_number")
