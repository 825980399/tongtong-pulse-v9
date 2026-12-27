"""493.73 批 · 泛指关系/指代路由 + fourway 口径修正 + 样本标签修复。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_index.fastpath import self_query_fastpath_explain as _f  # noqa: E402
from tools.m49345_fourway import fourway  # noqa: E402


# ══════════ 刀1：4 条路由缺口 ══════════

def test_m49373_knife1_four_routes():
    _expect = {
        "模块之间怎么连接": "module.graph",
        "哪个模块实现了它": "coref.ambiguous",
        "另外那个器官呢": "anaphora.need_context",
        "也许是那个器官": "ambiguous.clarify",
    }
    for _q, _aid in _expect.items():
        _r = _f(_q)
        assert _r.get("action_id") == _aid, f"{_q} -> {_r.get('action_id')}"
        # 不再答「该名称未收录」的 unknown 话术
        assert "该名称在本地器官/模块表未收录" not in str(_r.get("answer") or ""), \
            f"{_q} 仍走 unknown 话术"


def test_m49373_knife1_module_graph_has_counts():
    _r = _f("模块之间怎么连接")
    _a = str(_r.get("answer") or "")
    assert "模块图当前收录" in _a and "条边" in _a, _a


# ══════════ 刀2：fourway 口径 ══════════

def test_m49373_knife2_fourway_graceful_and_rate():
    _r = fourway()
    assert _r["graceful"] <= 7, f"graceful={_r['graceful']} 未降到 ≤7"
    _rate = _r.get("substantive_rate")
    # ★493.459 A177：裸词（不确定/某个/这个/那个/它）不再误进 fastpath，自评样本中的裸代词类
    #   改为返回空交原路径（fourway 记 none），故旧 87% 口径随行为修正下调；graceful 仍须 <=7。
    assert isinstance(_rate, (int, float)) and _rate >= 75.0, \
        f"substantive_rate={_rate}% 低于新口径 75%"


# ══════════ 刀3：样本标签 ══════════

def test_m49373_knife3_no_label_query():
    _p = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("样本缺失")
    _labels = {"未知器官状态", "模块名和器官混问", "模块+器官混合关系"}
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    _bad = [r.get("query") for r in _rows
            if str(r.get("query") or "").strip() in _labels]
    assert not _bad, f"仍有类别标签当 query：{_bad}"
