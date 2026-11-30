"""493.44 批 · fastpath 覆盖补全 + 动作选择修复 —— 回归测试。

数据依赖 `data/monitor/eval_samples_49322.jsonl`（gitignored，缺失则 skip）。
"""
import json
import os
import re

import pytest

from nucleus.self_index.fastpath import self_query_fastpath_explain

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_CODE = re.compile(r"organs/|nucleus/|\.py\b|Pulse\w+\.py")


def _rows():
    if not os.path.isfile(_SAMPLES):
        pytest.skip("样本缺失（data gitignored）")
    rows = [json.loads(l) for l in open(_SAMPLES, encoding="utf-8") if l.strip()]
    return [r for r in rows if not r.get("gold")]


def _is_bad_code(ans, cat):
    """问题代码路径：纯代码路径且非模块位置/代码指称、非模块图关系答案。"""
    s = str(ans or "")
    if not _CODE.search(s):
        return False
    if "模块图" in s or "条连接" in s:
        return False
    return cat not in ("08_模块位置", "10_代码指称")


def test_m49344_none_rate_below_40():
    rows = _rows()
    none = sum(1 for r in rows
               if not self_query_fastpath_explain(str(r.get("query") or "")).get("answer"))
    rate = none / max(1, len(rows))
    assert rate < 0.40, f"None 率 {rate:.1%} 未降到 <40%"


def test_m49344_bad_code_path_below_10():
    rows = _rows()
    bad = 0
    for r in rows:
        _ex = self_query_fastpath_explain(str(r.get("query") or ""))
        if _is_bad_code(_ex.get("answer"), str(r.get("category"))):
            bad += 1
    rate = bad / max(1, len(rows))
    assert rate < 0.10, f"问题代码路径率 {rate:.1%} 未降到 <10%"


def test_m49344_action_split_present():
    rows = _rows()
    acts = set()
    for r in rows:
        _ex = self_query_fastpath_explain(str(r.get("query") or ""))
        if _ex.get("action_id"):
            acts.add(_ex["action_id"])
    for _a in ("organ.status", "module.effect", "event.subscribe", "offline.local"):
        assert _a in acts, f"动作分流缺失 {_a}（当前动作：{sorted(acts)[:20]}）"


def test_m49344_extend_flags_exist():
    """刀6：两个独立回滚 flag 必须存在。"""
    import config
    assert hasattr(config, "M49344_FASTPATH_EXTEND_FLAG")
    assert hasattr(config, "M49344_ACTION_SPLIT_FLAG")
