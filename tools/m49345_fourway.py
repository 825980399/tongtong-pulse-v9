#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.45 刀1：实质回答率判据（four-way 分类）。

把 fastpath 答案分四类：
  * none      —— 无答案
  * code_path —— 含代码路径（且非模块图关系答案）
  * graceful  —— 礼貌拒答模板（"我查不到/需要前文/请说明/按字面理解/不知道"等）
  * substantive —— 实质回答（真正回答了问题，含模块图关系答案）

用途：日报 + 测试打 four-way 分布，避免把「礼貌拒答」当「正常答案」。
用法：`python tools/m49345_fourway.py`
"""
import json
import os
import re
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.self_index.fastpath import self_query_fastpath_explain  # noqa: E402

_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_CODE = re.compile(r"organs/|nucleus/|\.py\b|Pulse\w+\.py")
#: 礼貌拒答模板关键词（命中即 graceful，不算实质回答）
_GRACE = re.compile(
    r"我查不到|需要前文|请说明|按字面理解|我暂时|不知道|没有这个|不够明确|"
    r"未单独留存|无法|抱歉|未见异常|不能推断|请提供更多|不能凭|请确认|"
    r"请直接说明|没有足够的|未接入|不编造|查不到|没有找到|不能提供"
)


def classify(ans) -> str:
    """四类判据：none / code_path / graceful / substantive。"""
    _s = str(ans or "")
    if not _s:
        return "none"
    # 模块图关系答案（"我查了模块图：X↔Y N 条连接"）是实质结构答，不算 code_path
    if _CODE.search(_s) and "模块图" not in _s and "条连接" not in _s:
        return "code_path"
    if _GRACE.search(_s):
        return "graceful"
    return "substantive"


def fourway(rows=None) -> dict:
    """返回 {total, none, code_path, graceful, substantive, substantive_rate}。"""
    if rows is None:
        rows = [json.loads(l) for l in open(_SAMPLES, encoding="utf-8") if l.strip()]
    _ng = [r for r in rows if not r.get("gold")]
    _c = Counter()
    _by_cat = {}
    for _r in _ng:
        _ex = {}
        try:
            _ex = self_query_fastpath_explain(str(_r.get("query") or ""))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49345_fourway.explain", level="debug")
        _k = classify(_ex.get("answer"))
        _c[_k] += 1
        _cat = str(_r.get("category") or "unknown")
        _d = _by_cat.setdefault(_cat, Counter())
        _d[_k] += 1
    _n = len(_ng) or 1
    return {
        "total": len(_ng),
        "none": _c["none"], "code_path": _c["code_path"],
        "graceful": _c["graceful"], "substantive": _c["substantive"],
        "substantive_rate": round(_c["substantive"] / _n * 100, 1),
        "by_cat": {k: dict(v) for k, v in _by_cat.items()},
    }


def main() -> int:
    _r = fourway()
    print("[m49345] fourway total=%d none=%d code_path=%d graceful=%d substantive=%d "
          "substantive_rate=%.1f%%" % (
              _r["total"], _r["none"], _r["code_path"], _r["graceful"],
              _r["substantive"], _r["substantive_rate"]))
    # 按类别打印（graceful/substantive 明细，便于定位深水区）
    for _cat in sorted(_r["by_cat"]):
        _d = _r["by_cat"][_cat]
        print(f"  {_cat} | none={_d.get('none', 0)} code={_d.get('code_path', 0)} "
              f"grace={_d.get('graceful', 0)} subst={_d.get('substantive', 0)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
