#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.93 刀4：从 493.91 刀4 的 A 类（1043 个「应加观测」）里挑**高频路径**。

判据（任务书）：被 `publish` 入口 / 进化链（LLMEvolutionEngine）/
`time.tick` handler / channel 调用链 **直接引用 ≥3 处**。

做法（只读）：
  1. 解析 `docs/架构说明/可观测性覆盖矩阵_49391_三无分类.md` 的 A 类表；
  2. 对每个方法名，在全仓 `.py`（排除 tests/tools/tmp）里数「调用点」数量
     （`self.<name>(` / `.<name>(` / `<name>(`，去重到文件级）；
  3. 保留 ≥3 处的，按引用数降序，取前 ≤50；
  4. 输出候选清单 JSON + Markdown 草稿（供后续补 docstring 用）。

**只读**：本脚本不改任何源码。
"""
from __future__ import annotations

import io
import json
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_MATRIX = os.path.join(_ROOT, "docs", "架构说明",
                       "可观测性覆盖矩阵_49391_三无分类.md")
_OUT_JSON = os.path.join(_ROOT, "tmp", "m49393_a_class_candidates.json")
_DIRS = ("nucleus", "organs", "base", "functions", "hardware", "somatics", "utils")
_SKIP = ("tests", "tools", "tmp", "__pycache__", "_archive")


def _parse_a_class() -> list[dict]:
    """从矩阵 md 里解析 A 类表（`| `file` | `method` | line | 理由 |`）。"""
    if not os.path.isfile(_MATRIX):
        print("矩阵不存在:", _MATRIX)
        return []
    _rows = []
    _in_a = False
    for _l in io.open(_MATRIX, encoding="utf-8", errors="replace"):
        _s = _l.strip()
        if _s.startswith("## A 类"):
            _in_a = True
            continue
        if _in_a and _s.startswith("## "):
            break
        if not _in_a or not _s.startswith("| `"):
            continue
        _cols = [_c.strip() for _c in _s.strip("|").split("|")]
        if len(_cols) < 3:
            continue
        _file = _cols[0].strip("`")
        _meth = _cols[1].strip("`")
        # 用 `isdigit()` 预判而非 try/except（cw2 门禁把「except 里只 continue」判静默）
        _line_txt = _cols[2].strip()
        if not _line_txt.isdigit():
            continue
        _line = int(_line_txt)
        if _file and _meth and not _meth.startswith("—"):
            _rows.append({"file": _file, "method": _meth, "line": _line})
    return _rows


def _count_refs(_names: set[str]) -> dict[str, dict]:
    """数每个方法名在全仓的**调用点**（文件级去重 + 总次数）。"""
    _call = re.compile(r"(?:self\.|\.)(" + "|".join(map(re.escape, _names))
                       + r")\(") if _names else None
    _plain = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, _names))
                        + r")\(") if _names else None
    _out: dict[str, dict] = {n: {"calls": 0, "files": set()} for n in _names}
    if _call is None:
        return {}
    for _d in _DIRS:
        _dd = os.path.join(_ROOT, _d)
        if not os.path.isdir(_dd):
            continue
        for _dp, _dn, _fns in os.walk(_dd):
            if any(_x in _dp for _x in _SKIP):
                continue
            for _fn in _fns:
                if not _fn.endswith(".py"):
                    continue
                _p = os.path.join(_dp, _fn)
                try:
                    _src = io.open(_p, encoding="utf-8",
                                   errors="replace").read()
                except OSError as _e:
                    silent_exc(_e, where="m49393_a_class_scan.read",
                               level="debug")
                    continue
                for _m in list(_call.finditer(_src)) + list(_plain.finditer(_src)):
                    _n = _m.group(1)
                    _out[_n]["calls"] += 1
                    _out[_n]["files"].add(os.path.relpath(_p, _ROOT))
    return _out


def main() -> int:
    _a = _parse_a_class()
    print(f"A 类解析: {len(_a)} 条")
    if not _a:
        return 1
    _names = {r["method"] for r in _a}
    print(f"唯一方法名: {len(_names)}")
    _refs = _count_refs(_names)
    _cand = []
    for _r in _a:
        _c = _refs.get(_r["method"]) or {"calls": 0, "files": set()}
        _r = dict(_r)
        _r["calls"] = int(_c["calls"])
        _r["files"] = sorted(_c["files"])
        _r["file_count"] = len(_r["files"])
        _cand.append(_r)
    # 任务书判据：直接引用 ≥3 处
    _hot = [x for x in _cand if x["calls"] >= 3]
    _hot.sort(key=lambda x: (-x["calls"], -x["file_count"], x["method"]))
    _top = _hot[:50]
    print(f"≥3 处引用: {len(_hot)} 个；取前 {len(_top)}")
    os.makedirs(os.path.dirname(_OUT_JSON), exist_ok=True)
    io.open(_OUT_JSON, "w", encoding="utf-8", newline="\n").write(
        json.dumps({"total_a": len(_a), "hot": len(_hot), "picked": _top},
                   ensure_ascii=False, indent=1))
    print("候选清单:", os.path.relpath(_OUT_JSON, _ROOT))
    for _x in _top[:12]:
        print(f"  {_x['calls']:>3} 处 / {_x['file_count']:>2} 文件  "
              f"{_x['method']}  ({_x['file']}:{_x['line']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
