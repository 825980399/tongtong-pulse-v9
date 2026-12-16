# -*- coding: utf-8 -*-
"""★493.354 刀2(A116方案2)：窄口风险降级（测试文件 + json.load(open)/open().read → with 等价）。

只对 tests/ 下 .py 且 AST 归一化后除 open→with 外完全一致、字符串字面量原文未变的补丁生效。
"""
from __future__ import annotations

import ast
import copy
import io
import json
import tokenize

from nucleus._silent_except import silent_exc


def _is_test_file(path: str) -> bool:
    """★493.355 A122/A123：posixpath.normpath 归一，拒 .. 越界；不用 lstrip 字符集。"""
    import posixpath as _pp
    _raw = str(path or "").replace("\\", "/").strip()
    if not _raw:
        return False
    _p = _pp.normpath(_raw)
    if _p.startswith("..") or "/../" in _p or _p == "..":
        return False
    if ".." in _p.split("/"):
        return False
    return _p.startswith("tests/") and _p.endswith(".py")


def _string_tokens(src: str) -> list[str]:
    try:
        return [t.string for t in tokenize.generate_tokens(io.StringIO(src).readline)
                if t.type == tokenize.STRING]
    except Exception as _e:
        silent_exc(_e, "patch_risk_downgrade._string_tokens", level="debug")
        return []


def _inline_expr(open_call: ast.Call, kind: str, keywords=None) -> ast.expr:
    if kind == "json_load":
        # ★493.373 刀2：保留 json.load 的全部 keywords（含 **kwargs），不得丢弃
        return ast.Call(func=ast.Attribute(value=ast.Name(id="json", ctx=ast.Load()),
                                           attr="load", ctx=ast.Load()),
                        args=[open_call], keywords=copy.deepcopy(list(keywords or [])))
    # open(...).read()（仅无 args/无 keywords 的 read 才被识别）
    return ast.Call(func=ast.Attribute(value=open_call, attr="read", ctx=ast.Load()),
                    args=[], keywords=[])


class _InlineOpenWith(ast.NodeTransformer):
    """把已知的 with open(...) as f: v=json.load(f)/v=f.read() 内联回表达式。"""

    def __init__(self, mode: str = "keep"):
        self.changed = 0
        self.mode = mode
        self._pending = []

    def _handle_body(self, body):
        _new = []
        _subs = {}
        for st in body:
            if isinstance(st, ast.With) and len(st.items) == 1 and len(st.body) == 1:
                it = st.items[0]
                ctx = it.context_expr
                if (isinstance(ctx, ast.Call) and isinstance(ctx.func, ast.Name)
                        and ctx.func.id == "open" and isinstance(it.optional_vars, ast.Name)):
                    fname = it.optional_vars.id
                    b = st.body[0]
                    if isinstance(b, ast.Assign) and len(b.targets) == 1 and isinstance(b.targets[0], ast.Name):
                        vname = b.targets[0].id
                        val = b.value
                        kind = None
                        if (isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute)
                                and isinstance(val.func.value, ast.Name)
                                and val.func.value.id == "json"
                                and val.func.attr == "load"
                                and len(val.args) == 1 and isinstance(val.args[0], ast.Name)
                                and val.args[0].id == fname):
                            kind = "json_load"
                        elif (isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute)
                              and val.func.attr == "read" and isinstance(val.func.value, ast.Name)
                              and val.func.value.id == fname and not val.args and not val.keywords):
                            kind = "read"
                        if kind:
                            _kw373 = val.keywords if kind == "json_load" else None
                            _ex = _inline_expr(copy.deepcopy(ctx), kind, keywords=_kw373)
                            self.changed += 1
                            if self.mode == "keep":
                                _new.append(ast.Assign(
                                    targets=[ast.Name(id=vname, ctx=ast.Store())], value=_ex))
                            else:
                                _subs[vname] = _ex
                            continue
            if _subs:
                st = self._substitute(st, _subs)
            self.visit(st)
            _new.append(st)
        return _new

    def _substitute(self, node, subs):
        class _S(ast.NodeTransformer):
            def visit_Name(self, n):
                if isinstance(n.ctx, ast.Load) and n.id in subs:
                    return copy.deepcopy(subs[n.id])
                return n
        return _S().visit(node)

    def visit_FunctionDef(self, node):
        node.body = self._handle_body(node.body)
        return node

    def visit_Module(self, node):
        node.body = self._handle_body(node.body)
        return node

    def visit_With(self, node):
        # 非目标 with 原样保留（不归一等价）
        return node


def ast_open_with_equivalent(original_code: str, modified_code: str) -> tuple[bool, str]:
    try:
        _o = ast.parse(str(original_code or ""))
        _m = ast.parse(str(modified_code or ""))
    except SyntaxError as _e:
        silent_exc(_e, "patch_risk_downgrade.parse", level="debug")
        return False, "syntax_error:%s" % _e.msg
    # 字符串字面量原文（含 \u 转义）必须逐 token 相同
    if _string_tokens(str(original_code or "")) != _string_tokens(str(modified_code or "")):
        return False, "string_token_changed"
    if any(isinstance(n, ast.With) for n in ast.walk(_o)):
        return False, "original_has_with"
    _od = ast.dump(_o, include_attributes=False)
    _any = False
    for _mode in ("keep", "inline"):
        _tr = _InlineOpenWith(mode=_mode)
        _m2 = _tr.visit(copy.deepcopy(_m))
        if _tr.changed == 0:
            continue
        _any = True
        if _od == ast.dump(_m2, include_attributes=False):
            return True, "ast_equivalent_open_with"
    if not _any:
        return False, "no_open_with_pattern"
    return False, "ast_not_equivalent"


def can_downgrade_patch(patch: dict) -> tuple[bool, str]:
    if not isinstance(patch, dict):
        return False, "not_dict"
    # ★493.355 A122：与 approval_bridge.scope_ok 同一 target_files 口径（files 优先）
    try:
        from nucleus.evolution.approval_bridge import target_files as _tf
        _files = _tf(patch)
    except Exception as _e:
        silent_exc(_e, "patch_risk_downgrade.target_files", level="debug")
        _files = [str(patch.get("file") or "")] if patch.get("file") else []
    if not _files:
        return False, "no_target_files"
    for _f in _files:
        if not _is_test_file(_f):
            return False, "non_test_target:%s" % str(_f)[:120]
    return ast_open_with_equivalent(patch.get("original_code", ""), patch.get("modified_code", ""))


def effective_patch(patch: dict) -> tuple[dict, bool, str]:
    _ok, _why = can_downgrade_patch(patch)
    if not _ok:
        return patch, False, _why
    _cp = dict(patch)
    _cp["risk_level"] = "低"
    _cp["_risk_downgrade_reason"] = _why
    return _cp, True, _why
