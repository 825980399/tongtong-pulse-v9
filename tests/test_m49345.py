"""493.45 批 · 实质回答率判据 + 深水区 —— 回归测试。

数据依赖 `data/monitor/eval_samples_49322.jsonl`（gitignored，缺失则 skip）。
"""
import os

import pytest

from tools.m49345_fourway import fourway


def _fourway():
    if not os.path.isfile(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "data", "monitor", "eval_samples_49322.jsonl")):
        pytest.skip("样本缺失（data gitignored）")
    return fourway()


def test_m49345_substantive_rate_above_30():
    """实质回答率 >30%（不再把礼貌拒答当正常答案）。"""
    _r = _fourway()
    assert _r["substantive_rate"] > 30.0, f"实质率 {_r['substantive_rate']}% 未达 >30%"


def test_m49345_none_below_20():
    _r = _fourway()
    _n = _r["total"] or 1
    assert _r["none"] / _n < 0.20, f"None 率 {_r['none'] / _n:.1%} 未达 <20%"


def test_m49345_deepwater_substantive():
    """17 低置信歧义 / 20 反问否定：substantive >30%。"""
    _r = _fourway()
    _by = _r.get("by_cat") or {}
    for _cat in ("17_低置信歧义", "20_反问否定长文本"):
        _d = _by.get(_cat) or {}
        _t = sum(_d.values()) or 1
        assert _d.get("substantive", 0) / _t > 0.30, \
            f"{_cat} 实质率 {_d.get('substantive', 0) / _t:.1%} 未达 >30%"


def test_m49345_fourway_has_all_categories():
    """四类判据齐全（none/code_path/graceful/substantive 至少各出现一次或为 0）。"""
    _r = _fourway()
    for _k in ("none", "code_path", "graceful", "substantive"):
        assert _k in _r, f"four-way 缺 {_k}"
