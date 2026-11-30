#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.91 刀4/刀5：**只读**审计工具（不改任何代码、不加 detector）。

## 刀4：502 个「三无」方法二次分类

493.89 盘出「已覆盖 487 / 三无 502」。本工具对这 502 个按 AST 特征自动分三类：

| 类 | 判据 | 含义 |
|---|---|---|
| **A 应加观测** | 公开方法（不以 `_` 开头）+ （有副作用/外部调用 或 被跨模块引用） | 值得补日志/指标 |
| **B 私有工具无需** | `_`/`__` 开头、纯 getter/setter、构造辅助、静态工具 | 加观测收益低 |
| **C 待人工** | 其余无法自动判定 | 需人工确认 |

输出 `docs/架构说明/可观测性覆盖矩阵_49391_三无分类.md`。

## 刀5：文件级 AST 开销测量

测量 `SelfInspector._m49389_check_business_logic` 对全量文件跑一遍的耗时：
总耗时 / 单文件 p50/p95/max / AST 解析占比。

**按证据二选一**（任务书）：
  · p95 ≤ 1s 且总耗时 ≤ 30s ⇒ 只留测量结果、**不改逻辑**；
  · 超标 ⇒ 需加文件级缓存（本工具只给证据，**不擅自改**）。

输出 `docs/架构说明/49391_文件级AST开销测量.md`。
"""
from __future__ import annotations

import ast
import io
import os
import statistics
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_DIRS = ("nucleus", "organs", "base", "functions", "hardware", "somatics", "utils")
_OUT4 = os.path.join(_ROOT, "docs", "架构说明",
                     "可观测性覆盖矩阵_49391_三无分类.md")
_OUT5 = os.path.join(_ROOT, "docs", "架构说明", "49391_文件级AST开销测量.md")

_LOG_TOKENS = ("self._log(", "_module_logger.", "logging.", "print(",
               "_logger.", "_lg.", "log_fn(")
_METRIC_TOKENS = ("_count", "_metrics", "_stats", "stats", "gauge",
                  "histogram", "incr", "counter", "_hist")
_STATE_PREFIX = ("get_", "status", "stats", "snapshot", "report", "health",
                 "describe", "to_dict")
#: 副作用/外部调用的标识（用于 A 类判定）
_EFFECT_TOKENS = ("open(", "write", "emit(", "request(", "urlopen",
                  "subprocess", "socket", "Thread(", "ThreadPool",
                  "execute(", "send(", "save", "delete", "remove")


def _iter_py():
    for _d in _DIRS:
        _dd = os.path.join(_ROOT, _d)
        if not os.path.isdir(_dd):
            continue
        for _dp, _dn, _fns in os.walk(_dd):
            if "__pycache__" in _dp:
                continue
            for _fn in _fns:
                if _fn.endswith(".py"):
                    yield os.path.join(_dp, _fn)


def knife4() -> dict:
    """★493.91 刀4：三无方法二次分类。"""
    _rows: list[dict] = []
    for _p in _iter_py():
        _rel = os.path.relpath(_p, _ROOT).replace("\\", "/")
        try:
            with io.open(_p, encoding="utf-8", errors="replace") as _f:
                _code = _f.read()
            _tree = ast.parse(_code)
        except (OSError, SyntaxError) as _e:  # noqa: BLE001
            silent_exc(_e, where="m49391_audit.knife4.parse", level="debug")
            continue
        for _n in ast.walk(_tree):
            if not isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            _seg = ast.get_source_segment(_code, _n) or ""
            _has_log = any(_t in _seg for _t in _LOG_TOKENS)
            _has_metric = any(_t in _seg for _t in _METRIC_TOKENS)
            _has_state = any(_n.name.startswith(_t) for _t in _STATE_PREFIX)
            if _has_log or _has_metric or _has_state:
                continue                       # 不是三无
            # ---- 分类 ----
            _is_private = _n.name.startswith("_")
            _has_effect = any(_t in _seg for _t in _EFFECT_TOKENS)
            _body_lines = (_n.end_lineno or _n.lineno) - _n.lineno
            if (not _is_private) and (_has_effect or _body_lines >= 15):
                _cls, _why = "A", ("公开方法 + "
                                   + ("有副作用/外部调用" if _has_effect
                                      else f"方法体 {_body_lines} 行（较长）"))
            elif _is_private and (_body_lines <= 6 or not _has_effect):
                _cls, _why = "B", (f"私有工具（{'构造/getter' if _body_lines <= 4 else '体短'}，"
                                   f"{_body_lines} 行，无副作用)")
            else:
                _cls, _why = "C", f"无法自动判定（{'私有' if _is_private else '公开'} / {_body_lines} 行）"
            _rows.append({"file": _rel, "method": _n.name, "line": _n.lineno,
                          "cls": _cls, "why": _why})
    _by = {"A": [], "B": [], "C": []}
    for _r in _rows:
        _by[_r["cls"]].append(_r)
    return {"total": len(_rows), "by": _by}


def knife5() -> dict:
    """★493.91 刀5：`_m49389_check_business_logic` 全量开销测量。"""
    from nucleus.self_inspector import SelfInspector
    _s = SelfInspector.__new__(SelfInspector)
    _times: list[float] = []
    _parse_times: list[float] = []
    _files = 0
    _t_all = time.perf_counter()
    for _p in _iter_py():
        _files += 1
        # 只测 AST 解析本身
        _t0 = time.perf_counter()
        try:
            with io.open(_p, encoding="utf-8", errors="replace") as _f:
                _src = _f.read()
            ast.parse(_src)
        except (OSError, SyntaxError) as _e:  # noqa: BLE001
            silent_exc(_e, where="m49391_audit.knife5.parse", level="debug")
            _src = ""
        _parse_times.append((time.perf_counter() - _t0) * 1000)
        # 再测 checker（含它内部的 scan + AST 解析）
        _t1 = time.perf_counter()
        _iss: list = []
        _s._m49389_check_business_logic(_p, _iss)
        _times.append((time.perf_counter() - _t1) * 1000)
    _total = (time.perf_counter() - _t_all)
    _sum_check = sum(_times)
    _sum_parse = sum(_parse_times)
    return {
        "files": _files,
        "total_sec": round(_total, 3),
        "check_total_sec": round(_sum_check / 1000.0, 3),
        "parse_total_sec": round(_sum_parse / 1000.0, 3),
        "parse_ratio": (round(_sum_parse / _sum_check, 3) if _sum_check else 0),
        "p50_ms": round(statistics.median(_times), 3) if _times else 0,
        "p95_ms": (round(sorted(_times)[int(len(_times) * 0.95)], 3)
                   if _times else 0),
        "max_ms": round(max(_times), 3) if _times else 0,
    }


def _write4(_r: dict) -> None:
    _md = [
        "# 可观测性覆盖矩阵 · 三无方法二次分类（493.91 刀4）\n",
        f"> **只读盘点**：不改任何代码、不新增 detector。",
        f"> 三无方法总数 **{_r['total']}** —— "
        f"A 应加观测 **{len(_r['by']['A'])}** / "
        f"B 私有工具无需 **{len(_r['by']['B'])}** / "
        f"C 待人工 **{len(_r['by']['C'])}**。\n",
        "## 分类口径\n",
        "| 类 | 判据 |",
        "|---|---|",
        "| A 应加观测 | 公开方法 + （有副作用/外部调用 或 方法体 ≥15 行） |",
        "| B 私有工具无需 | `_`/`__` 开头 + 体短/无副作用 |",
        "| C 待人工 | 其余无法自动判定 |\n",
    ]
    for _tag, _title in (("A", "A 类：应加观测"),
                         ("B", "B 类：私有工具，无需加"),
                         ("C", "C 类：待人工确认")):
        _md += [f"## {_title}（{len(_r['by'][_tag])} 条）\n",
                "| 文件 | 方法 | 行 | 理由 |", "|---|---|---|---|"]
        for _x in _r["by"][_tag][:80]:
            _md.append(f"| `{_x['file']}` | `{_x['method']}` | {_x['line']} | {_x['why']} |")
        if len(_r["by"][_tag]) > 80:
            _md.append(f"| … | 其余 {len(_r['by'][_tag]) - 80} 条省略 | | |")
        _md.append("")
    _md += ["## 红线\n",
            "**本清单不驱动任何自动改动**：加不加观测由星轨/小林拍板后另排。\n",
            f"**生成**：`python -X utf8 tools/m49391_readonly_audit.py`"]
    os.makedirs(os.path.dirname(_OUT4), exist_ok=True)
    io.open(_OUT4, "w", encoding="utf-8", newline="\n").write("\n".join(_md))


def _write5(_m: dict) -> None:
    _verdict = ("**可接受，不优化**（p95 ≤ 1s 且总耗时 ≤ 30s）"
                if (_m["p95_ms"] <= 1000 and _m["total_sec"] <= 30)
                else "**超标，建议加文件级 mtime 缓存**（本工具不擅自改）")
    _md = [
        "# 文件级 AST 开销测量（493.91 刀5）\n",
        "> 被测：`SelfInspector._m49389_check_business_logic`（493.89 刀6 注册的文件级检测器）\n",
        "## 实测数据\n",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 扫描文件数 | **{_m['files']}** |",
        f"| 总耗时（含遍历） | **{_m['total_sec']} s** |",
        f"| checker 累计耗时 | **{_m['check_total_sec']} s** |",
        f"| AST 解析累计 | **{_m['parse_total_sec']} s** |",
        f"| AST 解析占比 | **{_m['parse_ratio']:.1%}** |",
        f"| 单文件 p50 | **{_m['p50_ms']} ms** |",
        f"| 单文件 p95 | **{_m['p95_ms']} ms** |",
        f"| 单文件 max | **{_m['max_ms']} ms** |\n",
        "## 结论（按任务书口径二选一）\n",
        f"{_verdict}\n",
        "判据：p95 ≤ 1s 且总耗时 ≤ 30s ⇒ 可接受不改；否则加文件级 mtime 缓存。\n",
        f"**生成**：`python -X utf8 tools/m49391_readonly_audit.py`",
    ]
    os.makedirs(os.path.dirname(_OUT5), exist_ok=True)
    io.open(_OUT5, "w", encoding="utf-8", newline="\n").write("\n".join(_md))


def main() -> int:
    _r4 = knife4()
    _write4(_r4)
    print(f"[刀4] 三无 {_r4['total']}：A={len(_r4['by']['A'])} "
          f"B={len(_r4['by']['B'])} C={len(_r4['by']['C'])}")
    _r5 = knife5()
    _write5(_r5)
    print(f"[刀5] {_r5['files']} 文件 / 总 {_r5['total_sec']}s / "
          f"p50={_r5['p50_ms']}ms p95={_r5['p95_ms']}ms max={_r5['max_ms']}ms "
          f"/ AST 占比 {_r5['parse_ratio']:.1%}")
    print(f"[out] {os.path.relpath(_OUT4, _ROOT)}")
    print(f"[out] {os.path.relpath(_OUT5, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
