#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.89 刀5（B3-2）：**可观测性覆盖矩阵**（只读盘点，不新增 detector）。

对关键器官/模块的**方法级**盘点：有无日志 / 有无指标 / 有无状态暴露。

判据（全部基于**源码静态扫描**，不跑活体）：
  · 日志：方法体里出现 `self._log(` / `_module_logger.` / `logging.` / `print(`
  · 指标：方法体里出现 `_count`/`_metrics`/`stats`/`gauge`/`histogram`/`incr`
  · 状态：方法名含 `get_`/`status`/`stats`/`snapshot`/`report`/`health`

输出 `docs/架构说明/可观测性覆盖矩阵_49389.md`。
"""
from __future__ import annotations

import ast
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_DOC = os.path.join(_ROOT, "docs", "架构说明", "可观测性覆盖矩阵_49389.md")

#: 关键文件（任务书点名 + 本批相关）
TARGETS = [
    ("organs/body/PulseHeart.py", "心脏（节律源）"),
    ("organs/brain/PulseInnerWorld.py", "内世界（推理）"),
    ("organs/body/PulseLung.py", "肺（LLM 渠道）"),
    ("nucleus/field/InfoField.py", "信息场（脉冲调度）"),
    ("nucleus/self_awareness/DailyScheduler.py", "每日调度"),
    ("nucleus/fields/SystemManager.py", "系统管理"),
    ("nucleus/reasoning/SafeEvolutionExecutor.py", "安全进化执行器"),
    ("nucleus/llm/channel_health.py", "渠道健康"),
    ("nucleus/soft_injury.py", "软伤队列"),
    ("nucleus/reasoning/self_refutation.py", "自反驳引擎"),
]
#: 兜底：找不到就按类名搜
_FALLBACK = {
    "nucleus/fields/SystemManager.py": ["SystemManager"],
}

_LOG_TOKENS = ("self._log(", "_module_logger.", "logging.", "print(",
               "_logger.", "_lg.", "log_fn(")
_METRIC_TOKENS = ("_count", "_metrics", "_stats", "stats", "gauge",
                  "histogram", "incr", "counter", "_hist")
_STATE_PREFIX = ("get_", "status", "stats", "snapshot", "report", "health",
                 "describe", "to_dict")


def _locate(_rel: str) -> str | None:
    _p = os.path.join(_ROOT, _rel.replace("/", os.sep))
    if os.path.isfile(_p):
        return _p
    # 兜底按类名搜
    for _cls in _FALLBACK.get(_rel, []):
        for _d in ("nucleus", "organs"):
            for _dp, _dn, _fns in os.walk(os.path.join(_ROOT, _d)):
                if "__pycache__" in _dp:
                    continue
                for _fn in _fns:
                    if _fn == f"{_cls}.py":
                        return os.path.join(_dp, _fn)
    return None


def _classify(_name: str, _src: str) -> tuple[bool, bool, bool]:
    _has_log = any(_t in _src for _t in _LOG_TOKENS)
    _has_metric = any(_t in _src for _t in _METRIC_TOKENS)
    _has_state = any(_name.startswith(_p) for _p in _STATE_PREFIX)
    return _has_log, _has_metric, _has_state


def scan() -> list[dict]:
    _rows: list[dict] = []
    for _rel, _label in TARGETS:
        _p = _locate(_rel)
        if _p is None:
            _rows.append({"file": _rel, "label": _label, "missing_file": True})
            continue
        _rel_actual = os.path.relpath(_p, _ROOT).replace("\\", "/")
        try:
            with io.open(_p, encoding="utf-8", errors="replace") as _f:
                _code = _f.read()
            _tree = ast.parse(_code)
        except (OSError, SyntaxError) as _e:  # noqa: BLE001
            silent_exc(_e, where="m49389_observability_matrix.parse", level="debug")
            _rows.append({"file": _rel_actual, "label": _label, "parse_error": True})
            continue
        for _n in ast.walk(_tree):
            if not isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            _seg = ast.get_source_segment(_code, _n) or ""
            _l, _m, _s = _classify(_n.name, _seg)
            _rows.append({
                "file": _rel_actual, "label": _label,
                "method": _n.name, "line": _n.lineno,
                "log": _l, "metric": _m, "state": _s,
                "covered": (_l or _m or _s),
            })
    return _rows


def main() -> int:
    _rows = scan()
    _ok = [r for r in _rows if r.get("covered")]
    _no_log = [r for r in _rows if r.get("covered") is False and not r["log"]]
    _no_metric = [r for r in _rows if r.get("covered") is False and not r["metric"]]
    _nothing = [r for r in _rows if r.get("covered") is False
                and not r["log"] and not r["metric"] and not r["state"]]
    _missing = [r for r in _rows if r.get("missing_file") or r.get("parse_error")]

    _md = ["# 可观测性覆盖矩阵（493.89 刀5）\n",
           f"> 静态扫描 {len(TARGETS)} 个关键文件，共 **{len(_rows)}** 个方法。",
           f"> 覆盖（有日志/指标/状态任一）：**{len(_ok)}**；"
           f"缺失：**{len(_rows) - len(_ok) - len(_missing)}**。",
           "> **本刀只盘点，不新增 detector**（任务书 §五：12.1 新大 detector 不排）。\n",
           "## 一、已覆盖（有日志/指标/状态）\n",
           "| 文件 | 方法 | 行 | 日志 | 指标 | 状态 |", "|---|---|---|---|---|---|"]
    for _r in _ok[:60]:
        _md.append(f"| `{_r['file']}` | `{_r['method']}` | {_r['line']} | "
                   f"{'Y' if _r['log'] else '-'} | "
                   f"{'Y' if _r['metric'] else '-'} | "
                   f"{'Y' if _r['state'] else '-'} |")
    if len(_ok) > 60:
        _md.append(f"| … | 其余 {len(_ok) - 60} 条省略 | | | | |")

    _md += ["", "## 二、缺日志（有指标或状态，但无日志）\n",
            "| 文件 | 方法 | 行 | 建议 |", "|---|---|---|---|"]
    for _r in _no_log[:40]:
        _md.append(f"| `{_r['file']}` | `{_r['method']}` | {_r['line']} | "
                   f"加一条 INFO/DEBUG（关键路径） |")
    if not _no_log:
        _md.append("| — | 无 | — | — |")

    _md += ["", "## 三、缺指标（有日志或状态，但无指标）\n",
            "| 文件 | 方法 | 行 | 建议 |", "|---|---|---|---|"]
    for _r in _no_metric[:40]:
        _md.append(f"| `{_r['file']}` | `{_r['method']}` | {_r['line']} | "
                   f"如需聚合统计，加计数器/直方图 |")
    if not _no_metric:
        _md.append("| — | 无 | — | — |")

    _md += ["", "## 四、三无（无日志/无指标/无状态）——**优先人工确认**\n",
            "| 文件 | 方法 | 行 |", "|---|---|---|"]
    for _r in _nothing[:40]:
        _md.append(f"| `{_r['file']}` | `{_r['method']}` | {_r['line']} |")
    if not _nothing:
        _md.append("| — | 无 | — |")

    if _missing:
        _md += ["", "## 五、未扫描到 / 解析失败\n", "| 目标 | 原因 |", "|---|---|"]
        for _r in _missing:
            _md.append(f"| `{_r['file']}` | "
                       f"{'文件不存在' if _r.get('missing_file') else '解析失败'} |")

    _md += ["", "## 六、结论与建议（**不自动改**）\n",
            "1. 三无方法大多是**私有工具/构造辅助**，不一定要加观测——"
            "请按「关键路径优先」人工确认；",
            "2. 缺指标但已有日志的，优先补**聚合计数器**（比刷日志更省磁盘）；",
            "3. 本刀**不新增 detector、不改任何代码**；"
            "确需补观测的请另排小批（并按 cw2/cw3 门禁走）。\n",
            f"**生成方式**：`python -X utf8 tools/m49389_observability_matrix.py`"
            f"（扫描 {len(_rows)} 个方法）。"]

    os.makedirs(os.path.dirname(_DOC), exist_ok=True)
    with io.open(_DOC, "w", encoding="utf-8", newline="\n") as _f:
        _f.write("\n".join(_md))
    print(f"[493.89 刀5] 扫描 {len(_rows)} 方法：已覆盖 {len(_ok)}、"
          f"缺日志 {len(_no_log)}、缺指标 {len(_no_metric)}、三无 {len(_nothing)}")
    print(f"[493.89 刀5] -> {os.path.relpath(_DOC, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
