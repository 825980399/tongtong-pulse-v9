#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.117 刀3：`pulse_tracer` 事件 dict 的**可变字段全量审计**（只读）。

跑法：``python tools/m493117_audit_pulse_event_mutable.py``

审计四件事：
1. 扫 `_events.append(...)` 的**构造点**（`log_publish` / `log_emit` / `log_receive`）；
2. 对每个事件的每个 key 判定类型：`str/int/float/bool/None` = 不可变；`list/dict/set` = 可变；
3. 扫 `log_receive` / `log_emit` 里对事件的**原地修改**（`.append(` / `.update(` / `.pop(` / `[k] =`）；
4. 比对 `_dump_pairs` 的 `_row` key 集合 ⇒ 找出**被借出**的可变字段。

输出：`data/reports/m493117_pulse_event_mutable_audit.json` + stdout 人读表。

★只读：不改 `utils/pulse_tracer.py`，只在 `data/reports/` 落审计报告。
"""
from __future__ import annotations

import ast
import io
import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493117_audit_pulse_event_mutable:stdout", level="debug")

_SRC_REL = "utils/pulse_tracer.py"
_OUT_REL = os.path.join("data", "reports", "m493117_pulse_event_mutable_audit.json")
#: 判定为"可变容器"的 AST 节点
_MUTABLE_NODES = (ast.List, ast.Dict, ast.Set)
#: 判定为"可变容器"的构造调用
_MUTABLE_CALLS = {"list", "dict", "set", "dedent"}


def _type_of(node: ast.AST) -> tuple[str, bool | None]:
    """返回 ``(类型名, 是否可变)``；`None` = 静态判不出。"""
    if isinstance(node, ast.Constant):
        _v = node.value
        if isinstance(_v, bool):
            return "bool", False
        if isinstance(_v, int):
            return "int", False
        if isinstance(_v, float):
            return "float", False
        if isinstance(_v, str):
            return "str", False
        if _v is None:
            return "null", False
        return type(_v).__name__, None
    if isinstance(node, ast.List):
        return "list", True
    if isinstance(node, ast.Dict):
        return "dict", True
    if isinstance(node, ast.Set):
        return "set", True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
            and node.func.id in _MUTABLE_CALLS:
        return node.func.id, True
    if isinstance(node, ast.Name):
        return "name(%s)" % node.id, None
    return type(node).__name__, None


def _dict_keys(node: ast.Dict) -> dict[str, ast.AST]:
    """`ast.Dict` ⇒ `{key_str: value_node}`（非字面量 key 跳过）。"""
    _out: dict[str, ast.AST] = {}
    for _k, _v in zip(node.keys, node.values):
        if isinstance(_k, ast.Constant) and isinstance(_k.value, str):
            _out[str(_k.value)] = _v
    return _out


def _find_func(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    for _n in tree.body:
        if isinstance(_n, ast.FunctionDef) and _n.name == name:
            return _n
    return None


def _append_sites(fn: ast.FunctionDef) -> list[dict]:
    """找 `_events.append(X)` 调用点，并回溯 X 的 dict 字面量。"""
    _locals: dict[str, ast.Dict] = {}
    for _n in ast.walk(fn):
        if isinstance(_n, ast.Assign) and isinstance(_n.value, ast.Dict):
            for _t in _n.targets:
                if isinstance(_t, ast.Name):
                    _locals[_t.id] = _n.value
    _sites = []
    for _n in ast.walk(fn):
        if not isinstance(_n, ast.Call):
            continue
        _f = _n.func
        if not (isinstance(_f, ast.Attribute) and _f.attr == "append"):
            continue
        _owner = _f.value
        if not (isinstance(_owner, ast.Name) and _owner.id == "_events"):
            continue
        _arg = _n.args[0] if _n.args else None
        _arg_name = _arg.id if isinstance(_arg, ast.Name) else None
        _d = _locals.get(_arg_name) if _arg_name else (
            _arg if isinstance(_arg, ast.Dict) else None)
        _sites.append({
            "func": fn.name,
            "line": _n.lineno,
            "arg": _arg_name or (ast.unparse(_arg) if _arg is not None else ""),
            "keys": _dict_keys(_d) if _d is not None else {},
        })
    return _sites


def _row_keys(fn: ast.FunctionDef) -> list[str]:
    """`_dump_pairs` 的 `_row` 都含哪些 key（字面量 + 后续下标赋值）。"""
    _keys: list[str] = []
    for _n in ast.walk(fn):
        if isinstance(_n, ast.Assign) and isinstance(_n.value, ast.Dict):
            for _t in _n.targets:
                if isinstance(_t, ast.Name) and _t.id == "_row":
                    _keys.extend(_dict_keys(_n.value).keys())
        if isinstance(_n, ast.Assign) and len(_n.targets) == 1:
            _t = _n.targets[0]
            if isinstance(_t, ast.Subscript) and isinstance(_t.value, ast.Name) \
                    and _t.value.id == "_row":
                _sl = _t.slice
                if isinstance(_sl, ast.Constant) and isinstance(_sl.value, str):
                    _keys.append(str(_sl.value))
    return sorted(set(_keys))


def _inplace_ops(fn: ast.FunctionDef) -> list[dict]:
    """函数体内对事件的原地修改（`.append/.update/.pop` 与 `X[k] =`）。"""
    _ops: list[dict] = []
    for _n in ast.walk(fn):
        if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute) \
                and _n.func.attr in ("append", "update", "pop", "remove", "clear"):
            _ops.append({"line": _n.lineno, "op": _n.func.attr,
                         "target": ast.unparse(_n.func.value)[:80]})
        elif isinstance(_n, ast.Assign) and len(_n.targets) == 1:
            _t = _n.targets[0]
            if isinstance(_t, ast.Subscript):
                _ops.append({"line": _n.lineno, "op": "setitem",
                             "target": ast.unparse(_t.value)[:80]})
    return _ops


def _runtime_types() -> dict:
    """旁证：真跑一次 `log_emit` + `log_receive`，取**运行期**类型（静态判不出的 `?` 靠它补）。

    全程 `_ISO_BASE_DIR` 指向系统临时目录，**不写** `data/monitor/`。
    """
    _out: dict = {"emit": {}, "receive": {}}
    try:
        import tempfile

        import utils.pulse_tracer as PT
        _orig_base = PT._ISO_BASE_DIR
        PT._ISO_BASE_DIR = tempfile.mkdtemp(prefix="m493117_d3_")
        PT._output_path = None
        PT._orphan_path = None
        try:
            _n0 = len(PT._events)
            PT.log_emit("m493117", "m493117.audit", "L0", pulse_id="p-audit-1")
            PT.log_receive("m493117.r", "m493117.audit", "m493117",
                           pulse_id="p-audit-1")
            _new = PT._events[_n0:]
            if len(_new) >= 2:
                _out["emit"] = {k: type(v).__name__ for k, v in _new[0].items()}
                _out["receive"] = {k: type(v).__name__ for k, v in _new[1].items()}
        finally:
            PT._ISO_BASE_DIR = _orig_base
            PT._output_path = None
            PT._orphan_path = None
    except Exception as _e_rt:  # noqa: BLE001
        silent_exc(_e_rt, where="m493117_audit_pulse_event_mutable::_runtime_types",
                   level="warning")
    return _out


def main() -> int:
    _src = (_ROOT / _SRC_REL).read_text(encoding="utf-8")
    _tree = ast.parse(_src)
    _funcs = {_n.name: _n for _n in _tree.body if isinstance(_n, ast.FunctionDef)}

    # ① 三个 append 点
    _sites: list[dict] = []
    for _fn_name in ("log_publish", "log_emit", "log_receive"):
        _fn = _funcs.get(_fn_name)
        if _fn is not None:
            _sites.extend(_append_sites(_fn))

    # ② 合并所有 key 的类型（任一可变 ⇒ 可变）
    _key_types: dict[str, dict] = {}
    for _s in _sites:
        for _k, _vnode in _s["keys"].items():
            _tname, _mutable = _type_of(_vnode)
            # ★初值 None（未知），不是 False —— 变量引用（`name(xxx)`）静态判不出类型，
            #   标成 False 会撒谎；`False` 只留给**确认是标量字面量**的 key。
            _cur = _key_types.setdefault(_k, {"types": [], "is_mutable": None,
                                              "declared_in": []})
            _cur["types"].append(_tname)
            if _mutable is True:
                _cur["is_mutable"] = True
            elif _mutable is False:
                # 只有「全部声明都是标量字面量」才算 False；只要有一条是变量引用（未知），
                # 就不能冒充 False（显示 `?`）——宁可标未知，也不撒谎说"安全"。
                if _cur["is_mutable"] is not True and not _cur.get("has_unknown"):
                    _cur["is_mutable"] = False
            else:
                _cur["has_unknown"] = True
                if _cur["is_mutable"] is not True:
                    _cur["is_mutable"] = None
            _cur["declared_in"].append("L%d" % _s["line"])

    # ③ 原地修改点（log_receive 是 matched_organs 的写入方）
    _ops = []
    for _fn_name in ("log_receive", "log_emit", "log_publish"):
        _fn = _funcs.get(_fn_name)
        if _fn is not None:
            for _op in _inplace_ops(_fn):
                _op["func"] = _fn_name
                _ops.append(_op)

    # 把 op 归到 key：**必须精确匹配 `['<key>']` / `["<key>"]`**，不能用子串
    #   （子串会把 `organ_name` 误算成 `organ` 的写点）。
    for _k, _info in _key_types.items():
        _pats = ("['%s']" % _k, '["%s"]' % _k)
        _writes = sorted({_op["line"] for _op in _ops
                          if any(_p in _op["target"] for _p in _pats)})
        _info["written_in"] = ["L%d" % _x for _x in _writes]

    # ④ 被 `_dump_pairs` 借出的可变 key
    _dp = _funcs.get("_dump_pairs")
    _rkeys = _row_keys(_dp) if _dp is not None else []
    _leaked = sorted([_k for _k, _v in _key_types.items()
                      if _v["is_mutable"] and _k in _rkeys])
    _unresolved = sorted([_k for _k, _v in _key_types.items()
                          if _v["is_mutable"] is None])
    _verdict = ("PASS: 唯一被借出的可变字段是 matched_organs（已由 493.117 刀2 显式复制）"
                if _leaked == ["matched_organs"]
                else ("FAIL: 还有未处理的泄漏点 %s" % _leaked if _leaked
                      else "PASS: 无被借出的可变字段"))

    _out = {
        "generated_at": time.time(),
        "file": _SRC_REL,
        "append_sites": [{"func": _s["func"], "line": _s["line"],
                          "arg": _s["arg"], "keys": sorted(_s["keys"].keys())}
                         for _s in _sites],
        "keys": _key_types,
        "mutable_keys": sorted([_k for _k, _v in _key_types.items()
                                if _v["is_mutable"] is True]),
        "unresolved_keys": _unresolved,
        "dump_pairs_row_keys": _rkeys,
        "leaked_mutable_keys": _leaked,
        "inplace_ops": _ops,
        "runtime_types": _runtime_types(),
        "verdict": _verdict,
    }

    _out_path = _ROOT / _OUT_REL
    _out_path.parent.mkdir(parents=True, exist_ok=True)
    with io.open(_out_path, "w", encoding="utf-8") as _f:
        json.dump(_out, _f, ensure_ascii=False, indent=1)

    # stdout 人读表
    print("%-24s %-10s %-8s %s" % ("key", "type", "mutable", "write_sites"))
    print("-" * 88)
    for _k in sorted(_key_types):
        _v = _key_types[_k]
        _mt = "YES" if _v["is_mutable"] else ("?" if _v["is_mutable"] is None else "no")
        _mark = "  <-- 已由刀2复制" if _k == "matched_organs" else ""
        print("%-24s %-10s %-8s %s%s" % (
            _k, ",".join(sorted(set(_v["types"])))[:10], _mt,
            ",".join(_v.get("written_in") or []) or "-", _mark))
    print("-" * 88)
    print("append_sites=", [(s["func"], s["line"]) for s in _out["append_sites"]])
    print("mutable_keys=", _out["mutable_keys"])
    print("leaked_mutable_keys=", _out["leaked_mutable_keys"])
    print("verdict=", _verdict)
    print("report=", str(_out_path))
    return 0 if _leaked in (["matched_organs"], []) else 2


if __name__ == "__main__":
    sys.exit(main())
