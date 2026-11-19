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
#: 效果/反事实超范围：诚实说明「只有结构数据、无效果副作用数据、不推断反事实」——正确应答，不计错误分母
#: （★493.48 刀3，小林裁决1：这是诚实回答而非超纲甩锅，单列 out_of_scope）
_OUT_OF_SCOPE = re.compile(
    r"反事实|效果与副作用|超出.{0,6}能力边界|因果与副作用|不能推断")
#: ★493.73 刀2：**诚实说明**白名单——「未收录/无法判断」（unknown）、「指代不明/需要前文」
#:   （coref/anaphora）都是正确答案，不该被 `_GRACE` 的「无法/请说明」误判成礼貌拒答。
# 注意：只认「指代不明：」（带冒号的诊断式），不认「你指代不明确」——
#   后者是旧的歧义分支（`ambiguous.clarify` 前身），仍应算 graceful。
_HONEST = re.compile(r"未收录|无法判断|指代不明：|需要前文")


def classify(ans, category=None) -> str:
    """六类判据：none / code_path / code_path_expected / out_of_scope / graceful / substantive。

    ★493.47 刀7：08_模块位置 / 10_代码指称 里「问模块在哪/职责、答代码路径」是
    正确回答，此前被误判为错误 code_path。现在按 category 单列为 code_path_expected，
    与 02/06 类「本应解剖/关系、却答代码路径」的 code_path（bad）区分开。
    ★493.48 刀3：效果/反事实的诚实回答单列 out_of_scope，不计错误分母。
    """
    _s = str(ans or "")
    if not _s:
        return "none"
    # 模块图关系答案（"我查了模块图：X↔Y N 条连接"）是实质结构答，不算 code_path
    if _CODE.search(_s) and "模块图" not in _s and "条连接" not in _s:
        if str(category or "") in ("08_模块位置", "10_代码指称"):
            return "code_path_expected"
        return "code_path"
    # ★493.48 刀3：效果/反事实超范围优先于 graceful（不推断反事实 ≠ 礼貌拒答）
    if _OUT_OF_SCOPE.search(_s):
        return "out_of_scope"
    # ★493.73 刀2：诚实说明（未收录/指代不明/需要前文）是**实质回答**——
    #   它给出了明确结论（"这个名称不存在"/"需要前文"），不是"我答不上来"的礼貌拒答。
    if _HONEST.search(_s):
        return "substantive"
    if _GRACE.search(_s):
        return "graceful"
    return "substantive"


def fourway(rows=None) -> dict:
    """返回五分类统计 {total, none, code_path, code_path_expected, graceful, substantive, ...}。"""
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
        _cat = str(_r.get("category") or "unknown")
        _k = classify(_ex.get("answer"), _cat)
        _c[_k] += 1
        _d = _by_cat.setdefault(_cat, Counter())
        _d[_k] += 1
    _n = len(_ng) or 1
    return {
        "total": len(_ng),
        "none": _c["none"], "code_path": _c["code_path"],
        "code_path_expected": _c["code_path_expected"],
        "out_of_scope": _c["out_of_scope"],
        "graceful": _c["graceful"], "substantive": _c["substantive"],
        "substantive_rate": round(_c["substantive"] / _n * 100, 1),
        "by_cat": {k: dict(v) for k, v in _by_cat.items()},
    }


def main() -> int:
    _r = fourway()
    _n = _r["total"] or 1
    # ★493.48 刀3：out_of_scope 不计错误分母（错误分母 = total - out_of_scope）
    _den = max(1, _r["total"] - _r.get("out_of_scope", 0))
    _eff = round((_r["substantive"] + _r["code_path_expected"]) / _den * 100, 1)
    print("[m49345] fourway total=%d none=%d code_path=%d code_path_expected=%d "
          "out_of_scope=%d graceful=%d substantive=%d substantive_rate=%.1f%% "
          "effective_rate=%.1f%% (den=%d)" % (
              _r["total"], _r["none"], _r["code_path"], _r["code_path_expected"],
              _r.get("out_of_scope", 0), _r["graceful"], _r["substantive"],
              _r["substantive_rate"], _eff, _den))
    # 按类别打印六分类（code_exp = code_path_expected，oos = out_of_scope）
    for _cat in sorted(_r["by_cat"]):
        _d = _r["by_cat"][_cat]
        print(f"  {_cat} | none={_d.get('none', 0)} code={_d.get('code_path', 0)} "
              f"code_exp={_d.get('code_path_expected', 0)} "
              f"oos={_d.get('out_of_scope', 0)} "
              f"grace={_d.get('graceful', 0)} subst={_d.get('substantive', 0)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
