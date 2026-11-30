#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.119 刀3：docs 里 6 个**已删 config 死键**的引用复核（只读，不改任何文档）。

跑法：``python tools/m493119_docs_deadkey_recheck.py``

做三件事：
1. 遍历 `docs/` 下的 `.md/.json/.txt`，统计 6 键的出现处数；
2. 把每个文件分类为「历史评审 / 施工记录」或「活跃配置说明」（README / 配置说明 / 活跃路线图 / 手册 / 指南）；
3. 产出 `data/reports/m493119_docs_deadkey_recheck_20261126.{md,json}`，
   结论写死：**若活跃类 0 处 ⇒ 96 处全为历史证据，不篡改，结案**；若活跃类 >0 ⇒ `ok=false` 并列出。

★红线：本脚本**只读**，绝不修改 `docs/` 下任何文件。
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493119_docs_deadkey_recheck:stdout", level="debug")

#: 493.95 删掉的 6 个 config 死键（`app_whitelist` 保留 notepad.exe、标 UNWIRED）
_KEYS = (
    "write_whitelist",
    "app_whitelist",
    "full_system_access",
    "block_media",
    "block_third_party_track",
    "block_auto_download",
)
#: 其中「**保留**」的键（未删、标 UNWIRED）——它在活跃文档被提及属正常状态记录，
#:   **不算**「已删死键的残留引用」（任务书 §三：6 键里 5 个全删 + `app_whitelist` 保留）
_RETAINED_KEYS = ("app_whitelist",)
_SUFFIXES = (".md", ".json", ".txt")
#: 判为「活跃配置说明」的路径/文件名特征（命中即活跃，需人工看）
_ACTIVE_PAT = ("README", "配置说明", "活跃路线图", "手册", "指南", "当前债务", "未排施工项")
#: 判为「历史评审 / 施工记录」的特征
_HIST_PAT = ("洞鉴", "烛微", "任务书", "交付报告", "归档", "archive", ".bak", "历史", "评审")


def _classify(rel: str) -> str:
    """返回 `active` / `history` / `other`。活跃优先判定（宁可误报活跃，不可漏）。"""
    _u = rel.replace("\\", "/")
    for _p in _ACTIVE_PAT:
        if _p in _u:
            return "active"
    for _p in _HIST_PAT:
        if _p in _u:
            return "history"
    return "other"


def main() -> int:
    _docs = _ROOT / "docs"
    _rows: list[dict] = []
    _total = 0
    for _dir, _subs, _files in os.walk(_docs):
        _subs[:] = [_s for _s in _subs if _s not in (".git", "__pycache__")]
        for _fn in _files:
            if not _fn.lower().endswith(_SUFFIXES):
                continue
            _p = Path(_dir) / _fn
            try:
                _txt = io.open(_p, encoding="utf-8", errors="replace").read()
            except OSError as _e_rd:  # noqa: BLE001
                silent_exc(_e_rd, where="m493119_docs_deadkey_recheck:read", level="debug")
                continue
            _rel = str(_p.relative_to(_ROOT))
            _hits = {_k: int(_txt.count(_k)) for _k in _KEYS}
            _sum = sum(_hits.values())
            if _sum <= 0:
                continue
            _total += _sum
            _rows.append({
                "file": _rel,
                "class": _classify(_rel),
                "hits": {_k: _v for _k, _v in _hits.items() if _v},
                "total": _sum,
            })

    _rows.sort(key=lambda r: (-r["total"], r["file"]))
    # ★按「文件类 × 键组（deleted / retained）」细分 —— 只有 **deleted 且 active** 才是真问题
    _by_class: dict[str, int] = {
        "active_deleted": 0, "active_retained": 0,
        "history_deleted": 0, "history_retained": 0,
        "other": 0,
    }
    for _r in _rows:
        _g = _r["class"]
        if _g == "other":
            _by_class["other"] += int(_r["total"])
            continue
        for _k, _v in _r["hits"].items():
            _grp = "retained" if _k in _RETAINED_KEYS else "deleted"
            _by_class["%s_%s" % (_g, _grp)] += int(_v)
    _active_rows = [r for r in _rows if r["class"] == "active"]
    _other_rows = [r for r in _rows if r["class"] == "other"]
    # 真问题 = 活跃文档里出现**已删键**
    _active_deleted_rows = []
    for _r in _active_rows:
        _d = {k: v for k, v in _r["hits"].items() if k not in _RETAINED_KEYS}
        if _d:
            _active_deleted_rows.append({"file": _r["file"], "hits": _d,
                                         "total": sum(_d.values())})

    _concl = ("活跃提及 %d 处**全部是保留键 `app_whitelist`**（标 UNWIRED），"
              "5 个已删键在活跃文档 **0 处** ⇒ 历史证据不篡改，结案"
              % _by_class["active_retained"]
              if (_by_class["active_deleted"] == 0 and _total > 0)
              else "发现活跃配置说明文档引用**已删键**，**不能结案**，需逐处处理")

    _out = {
        "keys": list(_KEYS),
        "retained_keys": list(_RETAINED_KEYS),
        "total_hits": _total,
        "by_class": _by_class,
        "files": len(_rows),
        "conclusion": _concl,
        "active_files": _active_rows,
        "active_deleted_files": _active_deleted_rows,
        "other_files": _other_rows,
        "rows": _rows,
        "ok": bool(_by_class["active_deleted"] == 0 and _total > 0),
    }

    _rd = _ROOT / "data" / "reports"
    _rd.mkdir(parents=True, exist_ok=True)
    with io.open(_rd / "m493119_docs_deadkey_recheck_20261126.json", "w",
                 encoding="utf-8") as _f:
        json.dump(_out, _f, ensure_ascii=False, indent=1)

    _lines = [
        "# 493.119 刀3：docs 中 6 个已删 config 死键的引用复核（只读结案）",
        "",
        "> 生成：`tools/m493119_docs_deadkey_recheck.py`（只读，未改任何 docs 文件）",
        "> 6 键：`write_whitelist` / `app_whitelist`（保留 notepad.exe，标 UNWIRED）/ "
        "`full_system_access` / `block_media` / `block_third_party_track` / `block_auto_download`",
        "",
        "## 统计",
        "",
        "| 项 | 值 |",
        "|---|---|",
        "| 总出现处数 | **%d** |" % _total,
        "| 涉及文件数 | %d |" % len(_rows),
        "| 历史评审/施工记录 · **已删键** | **%d 处** |" % _by_class["history_deleted"],
        "| 历史评审/施工记录 · 保留键 `app_whitelist` | %d 处 |"
        % _by_class["history_retained"],
        "| 活跃配置说明 · **已删键** | **%d 处** |" % _by_class["active_deleted"],
        "| 活跃配置说明 · 保留键 `app_whitelist` | %d 处 |"
        % _by_class["active_retained"],
        "| 未分类 | %d 处 |" % _by_class["other"],
        "",
        "## 分布表",
        "",
        "| 文件 | 类 | 键（处数） | 小计 |",
        "|---|---|---|---:|",
    ]
    for _r in _rows:
        _k = ", ".join("%s×%d" % (k, v) for k, v in sorted(_r["hits"].items()))
        _cls = {"active": "**活跃**", "history": "历史", "other": "未分类"}[_r["class"]]
        _lines.append("| `%s` | %s | %s | %d |" % (_r["file"], _cls, _k, _r["total"]))
    _lines += [
        "",
        "## 结论",
        "",
        "**%s**" % _concl,
        "",
    ]
    if _active_deleted_rows:
        _lines += ["### ⚠ 活跃文档里出现**已删键**（需处理）", ""]
        for _r in _active_deleted_rows:
            _lines.append("- `%s`：%s" % (_r["file"], _r["hits"]))
        _lines.append("")
    elif _active_rows:
        _lines += ["### 活跃文档里的提及（**全部是保留键 `app_whitelist`**，标 UNWIRED，正常）", ""]
        for _r in _active_rows:
            _lines.append("- `%s`：%s" % (_r["file"], _r["hits"]))
        _lines.append("")
    if _other_rows:
        _lines += ["### 未分类（建议人工确认）", ""]
        for _r in _other_rows:
            _lines.append("- `%s`：%d 处" % (_r["file"], _r["total"]))
        _lines.append("")

    with io.open(_rd / "m493119_docs_deadkey_recheck_20261126.md", "w",
                 encoding="utf-8", newline="") as _f:
        _f.write("\n".join(_lines))

    print(json.dumps({k: _out[k] for k in
                      ("total_hits", "by_class", "files", "conclusion", "ok")},
                     ensure_ascii=False, indent=1))
    print("report=", str(_rd / "m493119_docs_deadkey_recheck_20261126.md"))
    return 0 if _out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
