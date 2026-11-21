#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.87 刀5（活账 #10.5）：**动态发射点注册表**（只读，不改 emit 行为）。

## 背景

`nucleus/cognitive/organ_emits.py` 有「零发射器官声明」，`PulseCore` 注释提到
「117 发射点收口」，`CallGraphAnalyzer` 有 event 边，但**没有一份「谁能发什么事件、
在哪个层、什么优先级」的统一注册表**。后果：新增发射点没人知道、审计无从对账。

## 本工具做什么（只读）

1. **AST 扫描**全仓 `self._emit(...)` / `self.emit(...)` / `<obj>._emit(...)` 调用点；
2. 提取 `source(文件:行)` / `event(第一个参数，解析为常量名或字面量)` /
   `layer(关键字参数)` / `priority(关键字参数)`；
3. 输出 `data/monitor/emit_registry_49387.json`（排序确定，可复算）；
4. `--check` 模式：与已落盘 registry 对比，**新增点只告警不阻断**（避免噪音刷屏），
   退出码 0 = 无新增、1 = 有新增（供 CI 选择性接入）。

**红线**：本刀**不改任何 emit 行为**，只产出清单 + 校验。

用法：
    python -X utf8 tools/m49387_emit_registry.py            # 生成/更新 registry
    python -X utf8 tools/m49387_emit_registry.py --check    # 校验新增点
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_OUT = os.path.join(_ROOT, "data", "monitor", "emit_registry_49387.json")
_DIRS = ("nucleus", "organs", "base", "functions", "hardware", "somatics", "utils")
_EMIT_NAMES = {"_emit", "emit", "emit_event", "_emit_event"}


def _call_name(_node: ast.Call) -> str:
    _f = _node.func
    if isinstance(_f, ast.Attribute):
        return _f.attr
    if isinstance(_f, ast.Name):
        return _f.id
    return ""


def _arg_text(_node: ast.AST) -> tuple[str, str]:
    """返回 `(kind, text)`：kind ∈ {const_attr, literal, expr}。"""
    if isinstance(_node, ast.Attribute):
        _parts = []
        _cur: ast.AST | None = _node
        while isinstance(_cur, ast.Attribute):
            _parts.append(_cur.attr)
            _cur = _cur.value
        if isinstance(_cur, ast.Name):
            _parts.append(_cur.id)
            return "const_attr", ".".join(reversed(_parts))
        return "expr", ""
    if isinstance(_node, ast.Constant) and isinstance(_node.value, str):
        return "literal", _node.value
    if isinstance(_node, ast.Name):
        return "name", _node.id
    return "expr", ""


def scan() -> list[dict]:
    _rows: list[dict] = []
    for _d in _DIRS:
        for _dp, _dn, _fns in os.walk(os.path.join(_ROOT, _d)):
            if "__pycache__" in _dp:
                continue
            for _fn in _fns:
                if not _fn.endswith(".py"):
                    continue
                _p = os.path.join(_dp, _fn)
                _rel = os.path.relpath(_p, _ROOT).replace("\\", "/")
                try:
                    with open(_p, encoding="utf-8", errors="replace") as _f:
                        _src = _f.read()
                    _tree = ast.parse(_src)
                except (OSError, SyntaxError) as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49387_emit_registry.parse", level="debug")
                    continue
                # 记录每个 Call 所在的最内层函数名
                _fn_stack: list[str] = []

                def _walk(_n: ast.AST) -> None:
                    if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _fn_stack.append(_n.name)
                        for _c in ast.iter_child_nodes(_n):
                            _walk(_c)
                        _fn_stack.pop()
                        return
                    if isinstance(_n, ast.Call) and _call_name(_n) in _EMIT_NAMES:
                        _kind, _ev = (_arg_text(_n.args[0]) if _n.args
                                      else ("expr", ""))
                        _kw = {}
                        for _k in _n.keywords:
                            if _k.arg:
                                _vkind, _vtxt = _arg_text(_k.value)
                                if _vkind in ("const_attr", "literal", "name"):
                                    _kw[_k.arg] = _vtxt
                        _rows.append({
                            "source": f"{_rel}:{_n.lineno}",
                            "file": _rel,
                            "line": _n.lineno,
                            "func": _fn_stack[-1] if _fn_stack else "<module>",
                            "event": _ev,
                            "event_kind": _kind,
                            "layer": _kw.get("layer", ""),
                            "priority": _kw.get("priority", ""),
                        })
                    for _c in ast.iter_child_nodes(_n):
                        _walk(_c)

                _walk(_tree)
    _rows.sort(key=lambda x: (x["file"], x["line"]))
    return _rows


def _hash(_rows: list[dict]) -> str:
    _blob = json.dumps(_rows, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(_blob.encode("utf-8")).hexdigest()[:16]


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--check", action="store_true",
                     help="与已落盘 registry 对比，有新增返回 1")
    _ns = _ap.parse_args()
    _rows = scan()
    _by_event: dict[str, int] = {}
    _by_layer: dict[str, int] = {}
    for _r in _rows:
        _by_event[_r["event"] or "<dynamic>"] = _by_event.get(
            _r["event"] or "<dynamic>", 0) + 1
        _by_layer[_r["layer"] or "<unset>"] = _by_layer.get(
            _r["layer"] or "<unset>", 0) + 1
    _doc = {
        "batch": "493.87",
        "mode": "只读（不改 emit 行为）",
        "total": len(_rows),
        "fingerprint": _hash(_rows),
        "by_layer": dict(sorted(_by_layer.items())),
        "by_event_top": dict(sorted(_by_event.items(),
                                    key=lambda x: -x[1])[:30]),
        "rows": _rows,
    }
    if _ns.check:
        _old = {}
        try:
            if os.path.isfile(_OUT):
                with open(_OUT, encoding="utf-8") as _f:
                    _old = json.load(_f)
        except (OSError, json.JSONDecodeError) as _e:  # noqa: BLE001
            silent_exc(_e, where="m49387_emit_registry.load_old", level="warning")
        _old_src = {_r.get("source") for _r in (_old.get("rows") or [])}
        _new = [_r["source"] for _r in _rows if _r["source"] not in _old_src]
        if _new:
            print(f"[emit_registry] ⚠ 新增 {len(_new)} 个发射点（未登记）：")
            for _s in _new[:20]:
                print(f"  + {_s}")
            print("[emit_registry] 仅告警不阻断（首版噪音大，登记后接入 CI）")
            return 1
        print(f"[emit_registry] OK：{len(_rows)} 个发射点与登记表一致")
        return 0
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump(_doc, _f, ensure_ascii=False, indent=2)
    print(json.dumps({k: _doc[k] for k in
                      ("total", "fingerprint", "by_layer")},
                     ensure_ascii=False, indent=2))
    print(f"[m49387] -> {os.path.relpath(_OUT, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
