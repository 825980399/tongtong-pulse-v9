# -*- coding: utf-8 -*-
"""493.47 刀6：PulseEyes 无订阅跳过守卫（改查 InfoField._conditions）门禁用例。

背景：493.46 刀4 的守卫遍历 _event_handlers/_subscribers/_event_subscribers，
这三个属性在 InfoField 里根本不存在（0 处），守卫恒落 True、100% 不拦截。
493.47 刀6 改查真实订阅路由表 `_conditions`（各器官 get_resonance_conditions →
main.register_condition 填充），据此判断 STREAM_FRAME 是否有视觉皮层消费。
"""

import io
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config  # noqa: E402
from organs.senses.PulseEyes import PulseEyes  # noqa: E402
from nucleus.const import EyeEvent  # noqa: E402

EYES_SRC = os.path.join(ROOT, "organs", "senses", "PulseEyes.py")


def _mk(conditions):
    """只造判定所需的最小实例（不启动摄像头/线程）。"""
    _o = PulseEyes.__new__(PulseEyes)
    _o.info_field = types.SimpleNamespace(_conditions=conditions)
    return _o


def test_m49347_d6_stream_present_returns_true():
    """_conditions 里有 STREAM_FRAME（视觉皮层在位）→ 有消费者，不跳过。"""
    _o = _mk({
        "c1": {"condition": {"event_types": [EyeEvent.STREAM_FRAME]}},
    })
    assert _o._m49346_has_stream_consumer() is True


def test_m49347_d6_stream_absent_returns_false():
    """_conditions 里只有其它事件 → 无 STREAM_FRAME 消费者，跳过发射。"""
    _o = _mk({
        "c1": {"condition": {"event_types": [EyeEvent.VISUAL_QUERY]}},
    })
    assert _o._m49346_has_stream_consumer() is False


def test_m49347_d6_empty_conditions_returns_false():
    """_conditions 为空 dict（视觉皮层未注册）→ 无消费者，跳过。"""
    _o = _mk({})
    assert _o._m49346_has_stream_consumer() is False


def test_m49347_d6_info_field_none_conservative():
    """info_field 缺失 → 保守返回 True（不新增丢帧风险）。"""
    _o = PulseEyes.__new__(PulseEyes)
    _o.info_field = None
    assert _o._m49346_has_stream_consumer() is True


def test_m49347_d6_guard_fix_flag_off_falls_back():
    """★回滚：M49347_GUARD_FIX_FLAG 关 → 走 493.46 旧逻辑（三属性遍历，恒 True）。"""
    _old = getattr(config, "M49347_GUARD_FIX_FLAG", True)
    try:
        config.M49347_GUARD_FIX_FLAG = False
        _o = _mk({})  # 空 conditions，旧逻辑不查它 → 恒 True
        assert _o._m49346_has_stream_consumer() is True
    finally:
        config.M49347_GUARD_FIX_FLAG = _old


def test_m49347_d6_orphan_cleanup_flag_off_returns_true():
    """★回滚：M49346_ORPHAN_CLEANUP_FLAG 关 → 恒 True（旧行为，不拦截）。"""
    _old = getattr(config, "M49346_ORPHAN_CLEANUP_FLAG", True)
    try:
        config.M49346_ORPHAN_CLEANUP_FLAG = False
        _o = _mk({})
        assert _o._m49346_has_stream_consumer() is True
    finally:
        config.M49346_ORPHAN_CLEANUP_FLAG = _old


def test_m49347_d6_guard_queries_conditions_structure():
    """★结构断言：守卫改查 `_conditions`（真实订阅路由表），不再查不存在的三属性。"""
    _s = io.open(EYES_SRC, encoding="utf-8").read()
    _blk = _s[_s.index("def _m49346_has_stream_consumer"):]
    _blk = _blk[:_blk.index("def _stream_loop")] if "def _stream_loop" in _blk else _blk
    assert 'getattr(_if, "_conditions", None)' in _blk, "守卫必须查 _conditions"
    assert '"_event_handlers"' in _blk, "旧三属性遍历应保留为回退（flag 关时用）"


def test_m49347_d6_skip_branch_in_stream_loop():
    """★结构断言：推流循环里 `elif not _m49346_has_stream_consumer()` 跳过发射。"""
    _s = io.open(EYES_SRC, encoding="utf-8").read()
    assert "elif not self._m49346_has_stream_consumer():" in _s
