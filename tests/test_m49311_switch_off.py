# -*- coding: utf-8 -*-
"""★493.311 刀3/刀4：开关默认关、关时新增调用为 0、return 未动。"""
from __future__ import annotations

import config

_SRC = "organs/brain/PulseInnerWorld.py"


def _src():
    with open(_SRC, encoding="utf-8") as f:
        return f.read()


def test_switch_default_off():
    assert config.ENABLE_M49311_MULTIROUTE is False


def test_new_strategy_guarded_and_pulsecortex_untouched():
    s = _src()
    _i = s.index("[311] 策略选择")
    _seg = s[max(0, _i - 900):_i]
    assert "if _m311_on:" in _seg
    # import 必须在 if 里面（关时连 import 都不执行）
    _j = _seg.index("from nucleus.reasoning.StrategySelector import")
    assert _seg.index("if _m311_on:") < _j
    # PulseCortex 原有调用点仍在
    with open("organs/brain/PulseCortex.py", encoding="utf-8") as f:
        pc = f.read()
    assert "self._strategy_selector.select_strategy(" in pc
