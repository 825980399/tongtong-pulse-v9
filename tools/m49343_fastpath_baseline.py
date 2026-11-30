#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.43 刀2：fastpath 真实基线测量（150 条非 gold 全量）。

对 `data/monitor/eval_samples_49322.jsonl` 的全部非 gold 行跑
`nucleus.self_index.fastpath.self_query_fastpath_explain`（纯查询、不调大模型、不 emit），
统计：None 率 / 代码路径率（organs/、nucleus/、.py）/ 按类别分布。

输出：`docs/洞鉴与星轨对话/493.43_fastpath真实基线_20261115.md`
用法：`python tools/m49343_fastpath_baseline.py`
"""
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.self_index.fastpath import self_query_fastpath_explain  # noqa: E402

_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_OUT = os.path.join(_ROOT, "docs", "洞鉴与星轨对话", "493.43_fastpath真实基线_20261115.md")
_CODE_RE = re.compile(r"organs/|nucleus/|\.py\b|Pulse\w+\.py")


def _classify(ans):
    if not ans:
        return "none"
    _s = str(ans)
    # ★493.44：模块图关系答案（"我查了模块图：X↔Y N 条连接"）是结构性正确答，
    #   即使含模块名也不算「答成代码路径」。
    if "模块图" in _s or "条连接" in _s:
        return "ok"
    if _CODE_RE.search(_s):
        return "code_path"
    return "ok"


def main() -> int:
    rows = []
    with open(_SAMPLES, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line:
                try:
                    rows.append(json.loads(_line))
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49343_baseline.read", level="debug")
    _nongold = [r for r in rows if not r.get("gold")]
    stats = {"total": 0, "none": 0, "code_path": 0, "ok": 0}
    by_cat = {}
    details = []
    err = 0
    for r in _nongold:
        _q = str(r.get("query") or "")
        try:
            _ex = self_query_fastpath_explain(_q)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49343_baseline.explain", level="debug")
            err += 1
            _ex = {"answer": None, "action_id": None}
        _ans = _ex.get("answer")
        _cat = str(r.get("category") or "unknown")
        _kind = _classify(_ans)
        # ★493.44：08_模块位置 / 10_代码指称 问的就是「代码在哪」，答代码路径是正确答案
        if _kind == "code_path" and _cat in ("08_模块位置", "10_代码指称"):
            _kind = "ok"
        stats["total"] += 1
        stats[_kind] += 1
        _d = by_cat.setdefault(_cat, {"total": 0, "none": 0, "code_path": 0, "ok": 0})
        _d["total"] += 1
        _d[_kind] += 1
        details.append({"id": r.get("id"), "cat": _cat, "query": _q,
                        "kind": _kind, "action": _ex.get("action_id"),
                        "answer": str(_ans)[:120] if _ans else ""})
    _total = stats["total"] or 1
    md = [
        "# 493.43 刀2 · fastpath 真实基线（150 条非gold 全量）",
        "",
        f"> 样本：`eval_samples_49322.jsonl` 的非 gold **{stats['total']}** 条；"
        "接口：`self_query_fastpath_explain`（纯查询、不调大模型、不 emit）。",
        "",
        "## 一、总体",
        "",
        "| 指标 | 数量 | 占比 |",
        "|---|---|---|",
        f"| 总条数 | {stats['total']} | 100% |",
        f"| **answer=None（未命中）** | **{stats['none']}** | **{stats['none'] / _total * 100:.1f}%** |",
        f"| **含代码路径（organs/、nucleus/、.py）** | **{stats['code_path']}** | **{stats['code_path'] / _total * 100:.1f}%** |",
        f"| 正常答案 | {stats['ok']} | {stats['ok'] / _total * 100:.1f}% |",
        f"| explain 异常 | {err} | - |",
        "",
        "## 二、按类别分布",
        "",
        "| 类别 | 总数 | None | 代码路径 | 正常 |",
        "|---|---|---|---|---|",
    ]
    for _cat in sorted(by_cat):
        _d = by_cat[_cat]
        md.append(f"| {_cat} | {_d['total']} | {_d['none']} | {_d['code_path']} | {_d['ok']} |")
    md += [
        "",
        "## 三、逐条明细（前 60 条）",
        "",
        "| id | 类别 | 判定 | action | 答案预览 |",
        "|---|---|---|---|---|",
    ]
    for _d in details[:60]:
        md.append(f"| {_d['id']} | {_d['cat']} | {_d['kind']} | {_d['action']} | {_d['answer'][:60]} |")
    md += [
        "",
        "## 四、结论",
        "",
        f"- fastpath 对本批非gold：**None 率 {stats['none'] / _total * 100:.1f}%**、"
        f"**代码路径率 {stats['code_path'] / _total * 100:.1f}%**、"
        f"**正常 {stats['ok'] / _total * 100:.1f}%**。",
        "- 这是**真实基线**（不调大模型、不医学 prompt），用于判断「路由问题」还是「语义覆盖问题」。",
    ]
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        _f.write("\n".join(md) + "\n")
    print(f"[m49343] total={stats['total']} none={stats['none']} "
          f"code_path={stats['code_path']} ok={stats['ok']} err={err}")
    print(f"[m49343] 已写 {_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
