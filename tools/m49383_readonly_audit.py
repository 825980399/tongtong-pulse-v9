#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.83 刀4 + 刀6：**只读**审计（不动 data、不删测试）。

刀4：落盘旧补丁队列排查 —— 找 open 态的 `_schedule_next_beat` / `PulseHeart` 条目
        （493.82 已根治误报，但已落盘的旧队列可能重放）
刀6：测试瘦身审计 —— 重复用例 / 过时用例（引用已删函数）/ 保留，只出清单

输出：
  data/monitor/patch_queue_audit_49383.json
  data/monitor/test_slim_candidates_49383.json
"""
from __future__ import annotations

import ast
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_TARGETS = ("_schedule_next_beat", "PulseHeart")
_OPEN_STATES = ("open", "pending", "verified", "approved", "applied",
                "unresolved", "todo", "new")


def _read_json(_p: str):
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49383_readonly_audit.read_json", level="debug")
        return None


def _rows_of(_d) -> list:
    if isinstance(_d, list):
        return _d
    if isinstance(_d, dict):
        for _k in ("patches", "rows", "items", "issues", "data", "entries"):
            if isinstance(_d.get(_k), list):
                return _d[_k]
        return list(_d.values())
    return []


# ══════════ 刀4：旧补丁队列排查 ══════════

def audit_patch_queue() -> dict:
    _dirs = [os.path.join(_ROOT, "data", "patches"),
             os.path.join(_ROOT, "data", "reports", "code_review")]
    _files: list[str] = []
    for _d in _dirs:
        if not os.path.isdir(_d):
            continue
        for _fn in sorted(os.listdir(_d)):
            if _fn.endswith(".json"):
                _files.append(os.path.join(_d, _fn))
    _hits: list[dict] = []
    _scanned: list[dict] = []
    for _p in _files:
        _d = _read_json(_p)
        if _d is None:
            continue
        _rows = _rows_of(_d)
        _n_hit = 0
        for _r in _rows:
            if not isinstance(_r, dict):
                continue
            _blob = json.dumps(_r, ensure_ascii=False)
            if not any(_t in _blob for _t in _TARGETS):
                continue
            _st = str(_r.get("status") or _r.get("state") or "").lower()
            _is_open = (_st in _OPEN_STATES) or (not _st)
            if not _is_open:
                continue
            _n_hit += 1
            _hits.append({
                "file": os.path.relpath(_p, _ROOT),
                "id": _r.get("id") or _r.get("patch_id") or "",
                "method": _r.get("method") or "",
                "status": _st or "(empty)",
                "issue_type": _r.get("issue_type") or _r.get("type") or "",
                "created_at": _r.get("created_at") or _r.get("generated_at"),
            })
        _scanned.append({"file": os.path.relpath(_p, _ROOT),
                         "rows": len(_rows), "open_hits": _n_hit})
    return {
        "batch": "493.83",
        "ts": round(time.time(), 3),
        "mode": "只读（未删除/未裁决任何条目）",
        "scanned_files": len(_scanned),
        "files": _scanned,
        "open_hits": _hits,
        "open_hit_count": len(_hits),
        "conclusion": ("会重放：落盘队列仍有 open 态目标条目（需星轨批清理）"
                       if _hits else
                       "不会重放：落盘队列无遗留 open 态 `_schedule_next_beat`/`PulseHeart` 条目"),
    }


# ══════════ 刀6：测试瘦身审计（只读） ══════════

_TEST_RE = re.compile(r"^def (test_\w+)", re.M)


def audit_tests() -> dict:
    _tdir = os.path.join(_ROOT, "tests")
    _files = sorted(
        os.path.join(dp, f) for dp, _dn, _fns in os.walk(_tdir)
        for f in _fns if f.startswith("test_") and f.endswith(".py"))
    _names: dict[str, list[str]] = defaultdict(list)
    _stale: list[dict] = []
    _parse_err: list[dict] = []
    _total_tests = 0
    for _p in _files:
        _rel = os.path.relpath(_p, _ROOT).replace("\\", "/")
        try:
            with open(_p, encoding="utf-8", errors="replace") as _f:
                _src = _f.read()
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49383_readonly_audit.read_test", level="debug")
            continue
        try:
            _tree = ast.parse(_src)
        except SyntaxError as _e:
            silent_exc(_e, where="tools/m49383_readonly_audit.py::audit_tests.133", level="debug")
            _parse_err.append({"file": _rel, "error": f"SyntaxError: {_e}"})
            continue
        # 过时判定：文件里 import 的模块是否还存在
        for _n in ast.walk(_tree):
            if isinstance(_n, ast.ImportFrom) and _n.module and _n.level == 0:
                _mod = _n.module.replace(".", os.sep)
                if _n.module.startswith(("nucleus", "organs", "tools")):
                    if not (os.path.exists(os.path.join(_ROOT, _mod + ".py"))
                            or os.path.isdir(os.path.join(_ROOT, _mod))):
                        _stale.append({"file": _rel,
                                       "reason": f"import 的模块已不存在：{_n.module}",
                                       "line": _n.lineno})
            elif isinstance(_n, ast.Import):
                for _a in _n.names:
                    if _a.name.startswith(("nucleus.", "organs.", "tools.")):
                        _mod = _a.name.replace(".", os.sep)
                        if not (os.path.exists(os.path.join(_ROOT, _mod + ".py"))
                                or os.path.isdir(os.path.join(_ROOT, _mod))):
                            _stale.append({
                                "file": _rel,
                                "reason": f"import 的模块已不存在：{_a.name}",
                                "line": _n.lineno})
        for _m in _TEST_RE.finditer(_src):
            _names[_m.group(1)].append(_rel)
            _total_tests += 1
    _dups = [{"test": _k, "count": len(_v), "files": sorted(set(_v))}
             for _k, _v in _names.items() if len(set(_v)) > 1]
    _dups.sort(key=lambda x: -x["count"])
    return {
        "batch": "493.83",
        "ts": round(time.time(), 3),
        "mode": "只读（未删除/未修改任何测试）",
        "files_total": len(_files),
        "test_functions_total": _total_tests,
        "duplicate_candidates": _dups,
        "duplicate_count": len(_dups),
        "stale_candidates": _stale,
        "stale_count": len(_stale),
        "parse_error": _parse_err,
        "note": ("重复=同名 test 出现在多个文件（**可能是同名不同语义，需人工判断**，"
                 "不能自动删）；过时=import 的模块已不存在（这类会直接 collect error）。"
                 "删除/合并需星轨裁决后另批执行。"),
    }


def main() -> int:
    _out = os.path.join(_ROOT, "data", "monitor")
    os.makedirs(_out, exist_ok=True)
    _a = audit_patch_queue()
    with open(os.path.join(_out, "patch_queue_audit_49383.json"), "w",
              encoding="utf-8") as _f:
        json.dump(_a, _f, ensure_ascii=False, indent=2)
    print(f"[刀4] 扫描 {_a['scanned_files']} 文件，open 命中 {_a['open_hit_count']}")
    print(f"[刀4] 结论：{_a['conclusion']}")
    for _h in _a["open_hits"][:8]:
        print(f"   - {_h['file']} id={_h['id']} status={_h['status']} "
              f"type={_h['issue_type']}")

    _t = audit_tests()
    with open(os.path.join(_out, "test_slim_candidates_49383.json"), "w",
              encoding="utf-8") as _f:
        json.dump(_t, _f, ensure_ascii=False, indent=2)
    print(f"\n[刀6] 测试文件 {_t['files_total']} 个，test 函数 {_t['test_functions_total']} 个")
    print(f"[刀6] 重复候选 {_t['duplicate_count']} 组，过时候选 {_t['stale_count']} 处，"
          f"解析失败 {len(_t['parse_error'])} 个")
    for _d in _t["duplicate_candidates"][:6]:
        print(f"   - 重复 {_d['test']} ×{_d['count']}：{_d['files'][:3]}")
    for _s in _t["stale_candidates"][:6]:
        print(f"   - 过时 {_s['file']}:{_s['line']} {_s['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
