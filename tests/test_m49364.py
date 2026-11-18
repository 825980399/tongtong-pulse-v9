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


# ══════════ 刀4：模板话术收口 + 样本重造 ══════════

def test_m49364_knife4_template_no_unrecorded(monkeypatch):
    _on(monkeypatch, "M49364_D4_TEMPLATE_FIX")
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    for _q in ("另外那个器官呢", "也许是那个器官", "刚才那个器官现在怎样"):
        _a = str(f(_q).get("answer") or "")
        assert "你给的名称未收录" not in _a, f"{_q}: {_a}"
        assert "候选器官" in _a or "哪一个" in _a, _a


def test_m49364_knife4_sample_no_label_query():
    _p = os.path.join(_ROOT, "data", "monitor", "eval_review_20261118.jsonl")
    if not os.path.isfile(_p):
        pytest.skip("样本缺失")
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    _labels = {"模块名和器官混问", "未知器官状态"}
    assert not any(str(r.get("query") or "").strip() in _labels for r in _rows), \
        "类别标签仍被当成 query"


# ══════════ 刀5：per-organ 归因 ══════════

def test_m49364_knife5_per_organ_attribution(monkeypatch):
    _on(monkeypatch, "M49364_D5_PER_ORGAN_COUNT")
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _f._m49364_per_organ["心脏"] = {"matched": 10, "dispatched": 8,
                                    "reject_none": 1, "reject_concurrency": 1}
    _r = _f.get_per_organ_attribution()
    assert _r["enabled"] is True
    assert _r["organs"][0]["organ"] == "心脏"
    assert _r["organs"][0]["lost"] == 2
    assert _r["total_matched"] == 10 and _r["total_dispatched"] == 8


def test_m49364_knife5_off_no_data(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49364_D5_PER_ORGAN_COUNT", False)
    from nucleus.field.InfoField import InfoField
    assert InfoField().get_per_organ_attribution()["enabled"] is False


# ══════════ 刀6：内存 step 归因 + 频次升级 ══════════

def test_m49364_knife6_step_attribution_and_escalate(monkeypatch):
    _on(monkeypatch, "M49364_D6_STEP_ATTRIBUTE")
    from organs.core.PulseMetricsCollector import PulseMetricsCollector as C
    _c = C.__new__(C)
    assert _c._m49364_d6_step(1000.0) is None, "首次无 prev 不报"
    _r1 = _c._m49364_d6_step(2500.0)
    assert _r1 and _r1["step_mb"] == 1500.0 and not _r1["escalated"]
    _c._m49364_d6_step(3600.0)
    _r3 = _c._m49364_d6_step(4700.0)
    assert _r3 and _r3["steps_10min"] == 3 and _r3["escalated"] is True
    assert _r3["recent_modules"] or _r3["stack"], "必须带来源"


def test_m49364_knife6_off_no_attribution(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49364_D6_STEP_ATTRIBUTE", False)
    from organs.core.PulseMetricsCollector import PulseMetricsCollector as C
    _c = C.__new__(C)
    assert _c._m49364_d6_step(1000.0) is None
    assert _c._m49364_d6_step(3000.0) is None
