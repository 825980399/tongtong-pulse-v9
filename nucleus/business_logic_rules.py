#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.88 刀8/9（F1）：**业务逻辑 AST 规则**（只报不改，`auto_fixable=False`）。

## 四条规则（只接受「显式表 + literal」，变量目标不报）

| 规则 | 判据 | 反例（不报） |
|---|---|---|
| **B1 非法状态迁移** | `ALLOWED_TRANSITIONS/TRANSITIONS/TaskStage` 显式表存在时，`transition_to("LITERAL")` 的 literal 不在允许集并集 | `transition_to(var)` 变量目标 |
| **B2 空集合索引** | `parts = split/findall/list(...)` 后 `parts[0]/[-1]`，中间无 `if parts / len() / try` 守卫 | 有守卫 |
| **B3 空集合 min/max/sum** | `max(re.findall(...))` 等未先判空 | 有 `default=` / `if vals` |
| **B4 重复副作用** | 同一方法两互斥分支含相同 `_emit / open("w") / write_text` 文本且无幂等 guard | 有 guard |

## 红线（任务书 §〇）

- **只进检测结果/问题池**，`auto_fixable=False`，**不产生 patch**；
- **不接 `audit_problem_pool` 的 O3 自动消费**（避免被当作可自动修）。

issue schema：`{type: business_*, severity, message, file, line, auto_fixable: False, source: "49388.business_logic.v1"}`
"""
from __future__ import annotations

import ast
import re

SOURCE = "49388.business_logic.v1"

#: 状态迁移表名（B1）
_TRANSITION_TABLES = ("ALLOWED_TRANSITIONS", "TRANSITIONS", "TRANSITION_MAP",
                      "TaskStage", "STATE_TRANSITIONS")
#: 产出集合的调用（B2）
_COLLECT_CALLS = ("split", "findall", "list", "keys", "values", "items")
#: 聚合函数（B3）
_AGG_CALLS = ("max", "min", "sum")
#: 副作用（B4）
_SIDE_EFFECTS = ("_emit", "emit", "open", "write_text", "write_bytes")


def _issue(_type: str, _sev: str, _msg: str, _file: str, _line: int) -> dict:
    return {"type": _type, "severity": _sev, "message": _msg,
            "file": _file, "line": _line,
            "auto_fixable": False,          # ★红线：只报不改
            "source": SOURCE}


def _literal_table(_tree: ast.AST) -> set[str]:
    """收集模块级「状态迁移表」的字面量成员（只认 Assign/Dict/Set/List/Tuple）。"""
    _out: set[str] = set()
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Assign):
            continue
        _names = [t.id for t in _n.targets if isinstance(t, ast.Name)]
        if not any(_nm in _TRANSITION_TABLES for _nm in _names):
            continue
        for _v in ast.walk(_n.value):
            if isinstance(_v, ast.Constant) and isinstance(_v.value, str):
                _out.add(_v.value)
            elif isinstance(_v, ast.Attribute):
                _out.add(_v.attr)
    return _out


def check_b1(_tree: ast.AST, _rel: str) -> list[dict]:
    """B1：`transition_to("LITERAL")` 的 literal 不在任何允许集合里。"""
    _allowed = _literal_table(_tree)
    if not _allowed:
        return []          # 无表 ⇒ 不判（避免噪音）
    _out = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Call):
            continue
        _f = _n.func
        _nm = _f.attr if isinstance(_f, ast.Attribute) else (
            _f.id if isinstance(_f, ast.Name) else "")
        if not _nm.startswith("transition_to"):
            continue
        if not _n.args or not isinstance(_n.args[0], ast.Constant):
            continue        # 变量目标 ⇒ 不报
        _v = _n.args[0].value
        if not isinstance(_v, str):
            continue
        if _v not in _allowed:
            _out.append(_issue(
                "business_illegal_transition", "medium",
                f'状态迁移目标 "{_v}" 不在任何允许集合'
                f'（{sorted(_allowed)[:6]}…）', _rel, _n.lineno))
    return _out


def _has_guard_before(_lines: list[str], _idx: int, _var: str) -> bool:
    """B2/B3 守卫判定：在 `_idx` 之前若干行里有没有 `if <var>` / `len(<var>)` / `try:`。"""
    _lo = max(0, _idx - 12)
    _blk = "\n".join(_lines[_lo:_idx])
    if re.search(rf"\bif\s+{re.escape(_var)}\b", _blk):
        return True
    if re.search(rf"len\s*\(\s*{re.escape(_var)}\s*\)", _blk):
        return True
    if "try:" in _blk:
        return True
    return False


def check_b2(_tree: ast.AST, _rel: str, _src: str) -> list[dict]:
    """B2：`parts = split/findall/list(...)` 后 `parts[0]/[-1]` 且无守卫。"""
    _out = []
    _lines = _src.splitlines()
    _coll: set[str] = set()
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Assign):
            continue
        if not isinstance(_n.value, ast.Call):
            continue
        _f = _n.value.func
        _fn = _f.attr if isinstance(_f, ast.Attribute) else (
            _f.id if isinstance(_f, ast.Name) else "")
        if _fn not in _COLLECT_CALLS:
            continue
        for _t in _n.targets:
            if isinstance(_t, ast.Name):
                _coll.add(_t.id)
    if not _coll:
        return _out
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Subscript):
            continue
        _v = _n.value
        if not isinstance(_v, ast.Name) or _v.id not in _coll:
            continue
        _sl = _n.slice
        _is_first_last = (
            (isinstance(_sl, ast.Constant) and _sl.value == 0)
            or (isinstance(_sl, ast.UnaryOp) and isinstance(_sl.op, ast.USub)
                and isinstance(_sl.operand, ast.Constant)
                and _sl.operand.value == 1))
        if not _is_first_last:
            continue
        if _has_guard_before(_lines, _n.lineno - 1, _v.id):
            continue
        _out.append(_issue(
            "business_empty_index", "medium",
            f"`{_v.id}[…]` 前未见 `if {_v.id}` / `len({_v.id})` / try 守卫"
            f"（空集合会 IndexError）", _rel, _n.lineno))
    return _out


def check_b3(_tree: ast.AST, _rel: str, _src: str) -> list[dict]:
    """B3：`max(re.findall(...))` 等未判空。"""
    _out = []
    _lines = _src.splitlines()
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Call):
            continue
        _f = _n.func
        _fn = _f.id if isinstance(_f, ast.Name) else (
            _f.attr if isinstance(_f, ast.Attribute) else "")
        if _fn not in _AGG_CALLS:
            continue
        # 有 default= 参数 ⇒ 安全
        if any(_k.arg == "default" for _k in _n.keywords):
            continue
        if not _n.args:
            continue
        _a0 = _n.args[0]
        if not (isinstance(_a0, ast.Call)
                or isinstance(_a0, ast.ListComp)
                or isinstance(_a0, ast.GeneratorExp)):
            continue
        # 看这一行的上游 3 行有没有 `if vals`
        _lo = max(0, _n.lineno - 4)
        _blk = "\n".join(_lines[_lo:_n.lineno])
        if re.search(r"\bif\s+\w+\s*:", _blk):
            continue
        _out.append(_issue(
            "business_empty_aggregate", "low",
            f"`{_fn}(...)` 直接作用于可能为空的集合（空序列会 ValueError），"
            f"建议先判空或传 default=", _rel, _n.lineno))
    return _out


def check_b4(_tree: ast.AST, _rel: str, _src: str) -> list[dict]:
    """B4：同一方法两分支含相同副作用文本且无幂等 guard。"""
    _out = []
    _lines = _src.splitlines()
    for _fn in ast.walk(_tree):
        if not isinstance(_fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        _texts = [ln.strip() for ln in
                  _src.splitlines()[_fn.lineno - 1:_fn.end_lineno or _fn.lineno]]
        _si = [t for t in _texts
               if any(f"{_se}(" in t or f".{_se}(" in t for _se in _SIDE_EFFECTS)]
        if len(_si) < 2:
            continue
        # 完全相同的副作用行出现 ≥2 次 ⇒ 疑似互斥分支重复副作用
        _dups = {t for t in _si if _si.count(t) >= 2}
        if not _dups:
            continue
        # 有幂等 guard（_done / _emitted / idempot）⇒ 不报
        _blk = "\n".join(_texts)
        if re.search(r"(idempot|_emitted|_done|_fired)", _blk):
            continue
        _ln = next((_fn.lineno + i for i, t in enumerate(_texts)
                    if t in _dups), _fn.lineno)
        _out.append(_issue(
            "business_duplicate_side_effect", "low",
            f"方法 `{_fn.name}` 内相同副作用出现 ≥2 次（{list(_dups)[:2]}），"
            f"互斥分支可能重复执行", _rel, _ln))
    return _out


def scan(_src: str, _rel: str = "") -> list[dict]:
    """★493.88 刀8：跑四条规则（**纯函数，只读**）。"""
    try:
        _tree = ast.parse(_src)
    except SyntaxError as _e:
        # 语法错的文件不归本检测器管（由 parse_err 门禁负责报告），这里只记
        from nucleus._silent_except import silent_exc
        silent_exc(_e, where="business_logic_rules::scan.parse", level="debug")
        return []
    _out: list[dict] = []
    _out += check_b1(_tree, _rel)
    _out += check_b2(_tree, _rel, _src)
    _out += check_b3(_tree, _rel, _src)
    _out += check_b4(_tree, _rel, _src)
    return _out
