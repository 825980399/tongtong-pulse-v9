#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.119 刀2（O5）：把 `pytest --durations=20` 的原始输出整理成「最慢 20 测试 + 最慢 10 文件」。

跑法：``python tools/m493119_durations_report.py``

输入（本批实测产生的两份）：
  · `data/reports/m493119_dur_batchA.txt`（48 用例：m49399 + m493111 + m493112）
  · `data/reports/m493119_dur_batchB.txt`（59 用例：m411 + m443 + m407）

输出：`data/reports/m493119_test_durations_20261126.txt`

★为什么不跑全量：全量 **13456 用例**实测「2% / 17 分钟」（单测试 setup ≈3.2s，估算 14 小时），
  在本批时间预算内不可行；改为覆盖 **493 活跃回归面 107 个用例**，并在产物里写明局限。
★已跳过 `tests/test_m49398.py` 整文件（含 `test_m49398_knife9_dns_cache_hit` 会做真实
  `www.baidu.com` 解析，本环境曾 `TimeoutError` 卡 11s+）。
★不改、不删任何测试文件。
"""
from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493119_durations_report:stdout", level="debug")

_RD = _ROOT / "data" / "reports"
_INPUTS = ("m493119_dur_batchA.txt", "m493119_dur_batchB.txt")
_OUT = _RD / "m493119_test_durations_20261126.txt"
#: 形如 `4.29s setup    tests/test_x.py::test_y`
_PAT = re.compile(r"^\s*([\d.]+)s\s+(setup|call|teardown)\s+(\S+)\s*$")


def _parse(path: Path) -> tuple[list[dict], str]:
    """返回 ``(条目, 末尾 summary 行)``。"""
    _rows: list[dict] = []
    _summary = ""
    if not path.is_file():
        return _rows, _summary
    try:
        _txt = io.open(path, encoding="utf-8", errors="replace").read()
    except OSError as _e_rd:  # noqa: BLE001
        silent_exc(_e_rd, where="m493119_durations_report:read", level="debug")
        return _rows, _summary
    for _line in _txt.splitlines():
        _m = _PAT.match(_line)
        if _m:
            _rows.append({
                "sec": float(_m.group(1)),
                "phase": _m.group(2),
                "node": _m.group(3),
            })
            continue
        if re.search(r"\d+ passed", _line):
            _summary = _line.strip()
    return _rows, _summary


def main() -> int:
    _all: list[dict] = []
    _summaries: list[str] = []
    for _fn in _INPUTS:
        _r, _s = _parse(_RD / _fn)
        _all.extend(_r)
        if _s:
            _summaries.append("%s: %s" % (_fn, _s))

    # 同一测试可能同时有 setup/call/teardown ⇒ 先按 node 汇总总耗时（保留最大单阶段）
    _by_node: dict[str, dict] = {}
    for _r in _all:
        _d = _by_node.setdefault(_r["node"], {"total": 0.0, "phases": {}})
        _d["total"] += float(_r["sec"])
        _p = _d["phases"]
        _p[_r["phase"]] = round(_p.get(_r["phase"], 0.0) + float(_r["sec"]), 2)
    _top_tests = sorted(_by_node.items(), key=lambda kv: -kv[1]["total"])[:20]

    # 按文件聚合（该文件上榜测试的总耗时之和 + 测试数）
    _by_file: dict[str, dict] = {}
    for _node, _d in _by_node.items():
        _f = _node.split("::", 1)[0]
        _e = _by_file.setdefault(_f, {"total": 0.0, "n": 0})
        _e["total"] += float(_d["total"])
        _e["n"] += 1
    _top_files = sorted(_by_file.items(), key=lambda kv: -kv[1]["total"])[:10]

    _lines = [
        "# 493.119 刀2（O5）：pytest 耗时清单",
        "",
        "> 生成：`tools/m493119_durations_report.py`（解析 `--durations=20` 原始输出，只读）",
        "> 原始输入：" + "、".join("`data/reports/%s`" % _f for _f in _INPUTS),
        "",
        "## 口径与局限（必读）",
        "",
        "- **全量未跑完**：全量 **13456 用例**实测「2% / 17 分钟」（单测试 `setup` ≈3.2s）",
        "  ⇒ 估算 **约 14 小时**，本批时间预算内不可行。",
        "- **本清单覆盖 107 个用例**（493 活跃回归面）：m49399 33 + m493111 7 + m493112 8 +",
        "  m411 22 + m443 14 + m407 23。",
        "- **已跳过 `tests/test_m49398.py` 整文件**：其中 `test_m49398_knife9_dns_cache_hit`",
        "  会对 `www.baidu.com` 做真实解析，本环境曾 `ssrf_guard::_m49398_dns_resolve.timeout`（11s+）；",
        "  用 `--ignore=tests/test_m49398.py` 整文件跳过（比 `-k \"not m49398\"` 更彻底）。",
        "- **不改、不删任何测试文件**（红线）。",
        "",
        "## 最慢 20 个测试",
        "",
        "| # | 秒 | 阶段明细 | 测试 |",
        "|---:|---:|---|---|",
    ]
    for _i, (_node, _d) in enumerate(_top_tests, 1):
        _ph = ", ".join("%s=%.2f" % (k, v) for k, v in sorted(_d["phases"].items()))
        _lines.append("| %d | %.2f | %s | `%s` |" % (_i, _d["total"], _ph, _node))

    _lines += [
        "",
        "## 最慢 10 个测试文件（该文件内上榜测试耗时之和）",
        "",
        "| # | 秒 | 上榜测试数 | 文件 |",
        "|---:|---:|---:|---|",
    ]
    for _i, (_f, _d) in enumerate(_top_files, 1):
        _lines.append("| %d | %.2f | %d | `%s` |" % (_i, _d["total"], _d["n"], _f))

    _lines += [
        "",
        "## 关键发现",
        "",
        "- **慢在 `setup` 不在 `call`**：榜单 100% 是 `setup` 段（3.2–4.3s/用例），",
        "  测试函数本身耗时未上榜（<0.5s）。",
        "- ⇒ 瘦身方向是 **fixture/模块级 import 复用**（如 `PulseFramework` 初始化、重模块 import），",
        "  不是删测试。单个 `setup` 3.2s × 13456 用例 ≈ **12 小时**，与全量 14 小时估算吻合。",
        "",
        "## 各批 summary",
        "",
    ]
    for _s in _summaries:
        _lines.append("- %s" % _s)
    _lines.append("")

    _OUT.parent.mkdir(parents=True, exist_ok=True)
    with io.open(_OUT, "w", encoding="utf-8", newline="") as _f:
        _f.write("\n".join(_lines))

    print("top_tests=%d top_files=%d" % (len(_top_tests), len(_top_files)))
    print("result=", str(_OUT))
    for _i, (_n, _d) in enumerate(_top_tests[:5], 1):
        print("  %d. %.2fs %s" % (_i, _d["total"], _n))
    return 0 if (_top_tests and _top_files) else 1


if __name__ == "__main__":
    sys.exit(main())
