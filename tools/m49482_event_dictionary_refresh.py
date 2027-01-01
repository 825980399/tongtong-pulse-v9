# -*- coding: utf-8 -*-
"""★493.484 A203-P0 WP3 适配层：按需调用事件字典构建器。

生产侧 `EvolutionLoop.m49482_maybe_autorefresh_event_dictionary` 仅在开关开启时懒导入本适配层；
对事件字典工具（tools/m402_build_event_dictionary.py）的直接引用只留在 tools 层，
满足 test_m402_k1 TestIsolation「事件字典工具不得被生产代码直接 import」。
"""
from __future__ import annotations


def build_event_dictionary(root: str):
    """复用 tools.m402_build_event_dictionary.build_dictionary（不改判据/生成逻辑）。"""
    from tools.m402_build_event_dictionary import build_dictionary
    return build_dictionary(root)
