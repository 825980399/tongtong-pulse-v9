"""493.64 批 · gate3 18 条四维度修复 + 两项 P0 归因（6 刀各自独立开关）。"""
import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _on(monkeypatch, *names):
    import config
    for _n in names:
        monkeypatch.setattr(config, _n, True)


# ══════════ 刀1：4 类意图判别 ══════════

def test_m49364_knife1_intent_four_cases(monkeypatch):
    _on(monkeypatch, "M49364_D1_INTENT_RULE")
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    _expect = {
        "超时记忆它呢": "memory.query",
        "禁用胃会怎么样": "module.effect",
        "心跳存活信号谁来处理": "event.subscribe",
        "用户A说的那个它": "coref.ambiguous",
    }
    for _q, _aid in _expect.items():
        _r = f(_q)
        assert _r.get("action_id") == _aid, f"{_q} -> {_r.get('action_id')}（应 {_aid}）"


def test_m49364_knife1_off_keeps_old_behavior(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49364_D1_INTENT_RULE", False)
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    # 关闭时「禁用胃」仍走旧的状态分支（不回归现状）
    assert f("禁用胃会怎么样").get("action_id") != "module.effect"


# ══════════ 刀2：器官清单 / 模块位置 ══════════

def test_m49364_knife2_organ_list_and_module_path(monkeypatch):
    _on(monkeypatch, "M49364_D2_ROUTE_FIX")
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    _r = f("你有哪些器官")
    assert _r.get("action_id") == "organ.list", _r.get("action_id")
    assert "器官共" in str(_r.get("answer")), _r.get("answer")
    _r2 = f("哪个文件定义了InfoField")
    assert _r2.get("action_id") == "module.location", _r2.get("action_id")
    assert "InfoField.py" in str(_r2.get("answer")), _r2.get("answer")


# ══════════ 刀3：事件别名 + 未知对象 ══════════

def test_m49364_knife3_alias_and_not_found(monkeypatch):
    _on(monkeypatch, "M49364_D3_ALIAS_TABLE")
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    for _q in ("谁监听mouth", "谁订阅了心跳事件", "哪些器官监听脉冲批次",
               "谁在监听时间滴答", "哪些器官订阅状态巡检"):
        assert f(_q).get("action_id") == "event.subscribe", _q
    for _q in ("FooBar.py在哪", "查一下Nothing"):
        _r = f(_q)
        assert _r.get("action_id") == "object.not_found", _q
        assert "未收录" in str(_r.get("answer")), _q
    # 时间滴答必须映射到 time.tick（前缀优先），不能是 self_awareness.tick.200
    assert "time.tick" in str(f("谁在监听时间滴答").get("answer"))
