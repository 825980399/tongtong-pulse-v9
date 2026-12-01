# -*- coding: utf-8 -*-
"""
silent_fail_scan.py —— 全仓「静默失败」扫描（星轨自用，只读）

★493.182 口径 v2（烛微 181 裁定后修正；v1 见 git 历史）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
v1 的三处误判（烛微 181 抽查 17/17 实证）：
  FP-1 别名       `from nucleus._silent_except import silent_exc as _se` → `_se(e)` 不认
                  （且别名 import 常写在 handler 体内，模块级收集会漏）
  FP-2 返回值     `_res["error"]=...` / `failed_modules.append(...)` / `_err['error']=e`
                  （v1 只扫 ast.Call / ast.Raise，Assign 与 append 全看不见）
  FP-3 转调       `_hb_handle_failure(...)` / `_report_optimize_error(...)`
  FP-4 兜底 shim  `try: from ... import silent_exc  except: def silent_exc(...): pass`
                  （自举降级，不是业务裸吞）

v2 判定顺序（逐层）：
  1 ok              有 raise / print / exit / 非 debug 日志
  2 silent_exc      走 silent_exc（含 import 别名），记 level 与 where
  3 debug_only      只有 debug 级日志
  4 feedback(value) 返回值写出（Assign/AugAssign 到 error 类键、append 到失败/结果容器）
  5 feedback(delegate) 转调（call 名含 fail / error / exception / handle_ / report_ / note_）
  6 feedback(import_fallback) except 体内只有 `def silent_exc(...)` 自举兜底
  7 debug_only(cfp_excluded) 烛微 156 CSV 的 C-FP 精确命中
  8 exempt          永久豁免白名单 data/contracts/silent_permanent_exempt.json 命中
  9 none            真裸吞 → 计入 no_feedback

输出：
  stdout 摘要 + top 文件 + 按顶层目录归属
  data/reports/m493122_silent_fail_scan.json  （明细，供派单/抽查）

用法：
  python tools/xingrui/silent_fail_scan.py [--top 40] [--json path] [--exempt path]
"""

import ast
import json
import os
import sys
from collections import Counter, defaultdict

import sys as _sys169
_sys169.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from nucleus._silent_except import silent_exc  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SKIP_DIR_NAMES = {
    "docs", "tmp", "tests", "test", "__pycache__", ".git", ".venv", "venv",
    "site-packages", "node_modules", "archive", "bak", "backup",
    "docker_build_ctx", "历史备份归档",
}
SKIP_PATH_PARTS = ("bak_batch", "obsolete_to_trash", "m430_head", "_m121_base", "code_backups")

# ★493.182：silent_exc 的两个可 import 名
SX_BASE_NAMES = {"silent_exc", "silent_except"}
# 来源模块判定（`from nucleus._silent_except import ...` / `from x import silent_except`）
SX_IMPORT_MODULES = ("_silent_except", "silent_except")

LOG_ATTRS = {
    "debug", "info", "warning", "warn", "error", "critical", "exception",
    "log", "emit", "record_event", "record", "add_note", "write",
    "warn_once", "note", "trace",
}
# ★493.161 刀1（烛微 156 §一）：**下划线封装日志/审计调用**。
#   原实现只认 LOG_ATTRS 的短名（debug/info/warning/...），而 `_log_debug` /
#   `_log_ignored_exception` / `note_drop` 等封装归一后是 `log_debug` /
#   `log_ignored_exception` / `note_drop`，**不在 LOG_ATTRS** ⇒ 被误记入"真裸吞" 857，
#   其中 125 条属 C-FP（已有反馈）。这里单独列名单，命中即算"已反馈"（归 debug_only）。
LOG_WRAPPER_ATTRS = {
    "log_debug", "log_ignored_exception", "note_drop", "m450_log_exc",
    "m363_exc_note", "note_semantic_failure", "write_audit", "log_error",
    "log_safe", "log_rollover_cfg_error", "write_output", "m360_rollover_note",
    "log_line", "m344_note_tree_dropped", "m49366_safe_print",
    "record_consume_result", "record_protocol_event", "noise_reduce",
}

PRINT_NAMES = {"print"}
EXIT_ATTRS = {"exit", "fail", "abort"}

# ★493.182：返回值 / 容器 / 转调的识别词表
ERR_KEY_TOKENS = ("error", "err", "fail", "exception", "reason", "problem", "issue", "msg", "message")
CONTAINER_TOKENS = ("fail", "error", "err", "reject", "drop", "skip", "miss", "problem", "issue", "result", "results")
DELEGATE_TOKENS = ("fail", "error", "exception", "reject", "handle_", "_handle", "report_", "_report", "note_", "_note")
# ★493.182 补：日志系统自举诊断出口。调它 = 已留痕（stderr + logger_self_errors.log），
#   不是 no_feedback。名称按 norm 后比对（`_log_self_diag` → `log_self_diag`）。
DIAG_FUNCS = {"log_self_diag"}

DEFAULT_EXEMPT = os.path.join(ROOT, "tools", "xingrui", "silent_permanent_exempt.json")


def iter_py_files(root, excludes=()):
    """excludes：相对路径前缀列表（白名单的 exclude_prefixes，如 `.aionclaw-tmp/`）。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        if any(p in dirpath for p in SKIP_PATH_PARTS):
            continue
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), root).replace("\\", "/")
            if any(rel.startswith(str(x)) for x in excludes):
                continue
            yield os.path.join(dirpath, fn)


def call_name(node):
    """返回调用的短名（print / logger.warning / self._log ...）"""
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


def norm(name):
    """统一短名：去掉前导下划线，便于 `_log` / `_emit` 与 `log` / `emit` 同等识别"""
    return name.lstrip("_").lower() if name else ""


def _walk_scope(scope):
    """scope 可以是 AST 节点，也可以是 stmt 列表。"""
    if isinstance(scope, (list, tuple)):
        for s in scope:
            yield from ast.walk(s)
    elif isinstance(scope, ast.AST):
        yield from ast.walk(scope)


def sx_names(tree, body=None):
    """★493.182 FP-1：收集 silent_exc 的全部可用名（含 import 别名），norm 化。

    两个作用域都要扫：
      - tree：模块级 / 函数级 import
      - body：handler **体内**局部 import（`except: from ... import silent_exc as _se`）
    """
    names = set(SX_BASE_NAMES)
    scopes = [tree] if body is None else [tree, body]
    for sc in scopes:
        for n in _walk_scope(sc):
            if not isinstance(n, ast.ImportFrom):
                continue
            if not any(m in (n.module or "") for m in SX_IMPORT_MODULES):
                continue
            for a in n.names:
                if a.name in SX_BASE_NAMES:
                    names.add(a.asname or a.name)
    return {norm(x) for x in names}


def where_given(body) -> tuple:
    """★493.147 刀1：判断 handler body 里 silent_exc 的 where 是否给了。

    Returns:
        ``(has_where, first_call_line)`` —— 一个 handler 内多个 silent_exc 时
        取**第一个 call 行**（找不到 call 时为 None）。

    两条路径任一命中即 True：
      ① 位置参数 ``silent_exc(e, "x")`` / ``silent_exc(_t, f"...")`` / ``"x " + name``
      ② 关键字 ``where=``（值经 `_where_nonempty` 判定）

    ★493.182：识别名扩展为 sx_names 全集（含别名），否则 `_se(e, "...")` 会被误报缺 where。
    """
    _has = False
    _line = None
    _names = SX_BASE_NAMES | {"se", "se25", "se28", "silent", "sexc", "m345_se"}
    if isinstance(body, tuple) and len(body) == 2 and isinstance(body[1], set):
        _names, body = body[1], body[0]
    for _stmt in (body or []):
        for n in ast.walk(_stmt):
            if not (isinstance(n, ast.Call) and norm(call_name(n)) in _names):
                continue
            if _line is None:
                _line = getattr(n, "lineno", None)
            if len(n.args) >= 2 and _where_nonempty(n.args[1]):
                _has = True
            for k in n.keywords:
                if k.arg == "where" and _where_nonempty(k.value):
                    _has = True
    return _has, _line


def _where_nonempty(node) -> bool:
    """★493.147 刀1：判断 where 值是否「有值」—— 不再要求必须是字面量。

    判定：
      Constant   → bool(value)（""/None 不算有值）
      JoinedStr  → True（f-string 至少一个插值）
      BinOp +/%  → 递归看左操作数（"x " + name / "x %s" % name 都算有值）
      其他       → False（纯变量/调用，保守算无值，避免漏报）
    """
    if node is None:
        return False
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return _where_nonempty(node.left)
    return False


def _errish(s) -> bool:
    s2 = (s or "").lower()
    return any(t in s2 for t in ERR_KEY_TOKENS)


def value_feedback(body) -> str:
    """★493.182 FP-2：返回值写出算反馈。返回命中描述（空串=未命中）。

    三类：
      ① `_res["error"] = ...` / `obj.error = ...`  —— 写进错误字段
      ② `failed_modules.append(...)` / `_results.append(...)` —— 收集到失败/结果容器
      ③ `x.update({"error": ...})` —— update 到错误键
    """
    for stmt in body:
        for n in ast.walk(stmt):
            if isinstance(n, (ast.Assign, ast.AugAssign)):
                tgts = list(n.targets) if isinstance(n, ast.Assign) else [n.target]
                for t in tgts:
                    if isinstance(t, ast.Subscript):
                        k = t.slice
                        if isinstance(k, ast.Constant) and isinstance(k.value, str) and _errish(k.value):
                            return "assign[%r]" % (k.value,)
                    elif isinstance(t, ast.Attribute):
                        if _errish(t.attr):
                            return "attr:" + t.attr
                    elif isinstance(t, ast.Name):
                        if _errish(t.id):
                            return "name:" + t.id
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                if n.func.attr not in ("append", "extend", "add", "update", "setdefault"):
                    continue
                v = n.func.value
                vn = v.id if isinstance(v, ast.Name) else (v.attr if isinstance(v, ast.Attribute) else "")
                if vn and any(t in vn.lower() for t in CONTAINER_TOKENS):
                    return n.func.attr + "->" + vn
                # update({"error": ...}) 这类字面键
                if n.func.attr in ("update", "setdefault") and n.args:
                    a0 = n.args[0]
                    if isinstance(a0, ast.Dict):
                        for kk in a0.keys:
                            if isinstance(kk, ast.Constant) and isinstance(kk.value, str) and _errish(kk.value):
                                return "update[%r]" % (kk.value,)
    return ""


def delegated(body, _names) -> str:
    """★493.182 FP-3：转调算反馈（异常交给专门处理器）。

    排除 silent_exc 自身；命中词表见 DELEGATE_TOKENS。
    """
    for stmt in body:
        for n in ast.walk(stmt):
            if not isinstance(n, ast.Call):
                continue
            nm = norm(call_name(n))
            if not nm or nm in _names:
                continue
            if nm in DIAG_FUNCS:
                return nm
            if any(t in nm for t in DELEGATE_TOKENS):
                return nm
    return ""


def import_fallback(body, _names) -> str:
    """★493.182 FP-4：`except Exception: def silent_exc(...)` 自举兜底。

    只认 handler **直接 body** 的顶层 FunctionDef（不是 walk），
    因为这就是该模式的原形：import 失败 → 就地定义一个不做事的兜底。
    """
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and norm(stmt.name) in _names:
            return "def " + stmt.name
    return ""


def has_feedback(body, _names, tree=None):
    """体内是否存在反馈通道。
    返回 (state, level, rule)：
      state = "ok"         有 raise / 非 debug 日志 / print / exit
              "silent_exc" 走了 silent_exc（level 参数决定可见度）
              "debug_only" 只有 debug 级日志
              "feedback"   返回值 / 转调 / 自举兜底（rule 记录哪一类）
              "none"       完全无反馈
    """
    dbg_seen = False
    sx_level = None
    _nm = _names if tree is None else sx_names(tree, body)
    for stmt in body:
        for n in ast.walk(stmt):
            if isinstance(n, ast.Raise):
                return "ok", None, "raise"
            if isinstance(n, ast.Call):
                nm = call_name(n)
                nnm = norm(nm)
                if nnm in _nm:
                    lv = "debug"
                    for k in n.keywords:
                        if k.arg == "level" and isinstance(k.value, ast.Constant):
                            lv = str(k.value.value)
                    sx_level = lv
                    continue
                if nnm in PRINT_NAMES or nnm in EXIT_ATTRS:
                    return "ok", None, "print/exit"
                # ★493.161 刀1：下划线封装（已有日志/审计反馈）⇒ 归 debug_only 而非"真裸吞"
                if nnm in LOG_WRAPPER_ATTRS:
                    dbg_seen = True
                    continue
                if nnm in LOG_ATTRS:
                    lvl = "debug" if nnm == "debug" else "log"
                    if nnm != "debug":
                        for a in list(n.args) + [k.value for k in n.keywords]:
                            src = ast.unparse(a) if hasattr(ast, "unparse") else ""
                            if "DEBUG" in src:
                                lvl = "debug"
                    if lvl == "log":
                        return "ok", None, "log:" + nnm
                    dbg_seen = True
    if sx_level is not None:
        return "silent_exc", sx_level, "silent_exc"
    if dbg_seen:
        return "debug_only", None, "debug"
    # ★493.182：三条新识别（顺序：返回值 > 转调 > 自举兜底）
    _v = value_feedback(body)
    if _v:
        return "feedback", None, "value:" + _v
    _d = delegated(body, _nm)
    if _d:
        return "feedback", None, "delegate:" + _d
    _s = import_fallback(body, _nm)
    if _s:
        return "feedback", None, "import_fallback:" + _s
    return "none", None, "none"


def body_shape(body):
    kinds = [type(s).__name__ for s in body]
    if len(body) == 1:
        if isinstance(body[0], ast.Pass):
            return "pass_only"
        if isinstance(body[0], ast.Return):
            return "return_only"
        if isinstance(body[0], (ast.Continue, ast.Break)):
            return "continue_only"
    return "other"


def _load_cfp_exclude(csv_path=None) -> set:
    """★493.161 刀1（修订）：读烛微 156 明细 CSV 的 C-FP 行，返回 `{(file, line)}` 排除集。

    为什么改成读 CSV 而不是"按 call 名"（第一版的 730 差 2）：
      `_noise_reduce` 在 C-FP 清单里只有 2 条，全仓实际被调用 4 次 —— 按名字只能全收或全不收。
      精确到 125 条必须按 `(file, line)`。

    CSV 里 C-FP 的标记在 **`reason` 列**（形如 `C-FP 已有反馈:_m49366_safe_print`），
    `precision` 列是空的（不要按 precision 筛）。
    """
    import csv as _csv
    _p = csv_path or os.environ.get(
        "PULSE_SILENT_CFP_CSV",
        os.path.join(ROOT, "docs", "烛微与星轨对话", "分析报告",
                     "烛微_493.156前置_静默刀2分级_明细.csv"))
    _out = set()
    if not os.path.isfile(_p):
        return _out
    try:
        with open(_p, encoding="utf-8-sig", newline="") as _f:
            for _r in _csv.DictReader(_f):
                if not str(_r.get("reason") or "").startswith("C-FP"):
                    continue
                _file = str(_r.get("file") or "").replace("\\", "/")
                try:
                    _line = int(_r.get("line") or 0)
                except (TypeError, ValueError) as _e_line:
                    # cw2 要求：不得静默 continue（这条只是"CSV 某行 line 字段脏"，可跳过但留痕）
                    sys.stderr.write(
                        f"[493.161] CSV line 字段非法(跳过该行): "
                        f"{type(_e_line).__name__}: {_e_line}\n")
                    continue
                if _file and _line:
                    _out.add((_file, _line))
    except Exception as _e:
        sys.stderr.write(f"[493.161] 读 C-FP CSV 失败(视为空集): {type(_e).__name__}: {_e}\n")
    return _out


def load_exempt(path=None):
    """★493.182：读永久豁免白名单。失败一律视为空（不阻断扫描）。

    返回 ``(entries, path, exclude_prefixes)`` —— exclude_prefixes 用于
    排除扫不进范围的目录（如一次性探针目录 `.aionclaw-tmp/`）。
    """
    p = path or os.environ.get("PULSE_SILENT_EXEMPT", DEFAULT_EXEMPT)
    if not os.path.isfile(p):
        return [], p, []
    try:
        with open(p, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        sys.stderr.write(f"[493.182] 读豁免白名单失败(视为空): {type(e).__name__}: {e}\n")
        return [], p, []
    if isinstance(data, dict):
        entries = data.get("exempt", [])
        excl = data.get("exclude_prefixes", []) or []
    elif isinstance(data, list):
        entries, excl = data, []
    else:
        entries, excl = [], []
    return (entries if isinstance(entries, list) else []), p, (excl if isinstance(excl, list) else [])


def exempt_hit(entries, rel, fq, et, shp):
    """四维匹配：path 必填；func / except_type / shape 缺省则通配。"""
    reln = rel.replace("\\", "/")
    for e in entries:
        if not isinstance(e, dict):
            continue
        p = str(e.get("path") or "").replace("\\", "/")
        if p and p != reln and not reln.endswith("/" + p):
            continue
        f = e.get("func")
        if f and f != fq:
            continue
        t = e.get("except_type")
        if t and t != et:
            continue
        s = e.get("shape")
        if s and s != shp:
            continue
        return e
    return None


def build_parent_map(tree):
    pm = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            pm[c] = p
    return pm


def func_qualname(node, pm):
    """handler 所属函数/类限定名；模块级返回 `<module>`。"""
    parts = []
    cur = node
    while cur is not None:
        cur = pm.get(cur)
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parts.append(cur.name)
    return ".".join(reversed(parts)) or "<module>"


def top_bucket(rel):
    p = rel.replace("\\", "/")
    return p.split("/")[0] if "/" in p else "<root>"


def main():
    top_n = 40
    out_json = os.path.join(ROOT, "data", "reports", "m493122_silent_fail_scan.json")
    exempt_path = None
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--top" and i + 1 < len(args):
            top_n = int(args[i + 1])
        if a == "--json" and i + 1 < len(args):
            out_json = args[i + 1]
        if a == "--exempt" and i + 1 < len(args):
            exempt_path = args[i + 1]

    # ★493.161 刀1（修订）：C-FP 精确排除（125 条，读 CSV 的 (file,line)）
    _cfp_exclude = _load_cfp_exclude()
    _exempt, _exempt_p, _excl = load_exempt(exempt_path)

    files = list(iter_py_files(ROOT, _excl))

    total_except = 0
    bare_cnt = 0
    nofb_cnt = 0
    dbg_cnt = 0
    sx_cnt = 0
    fb_cnt = 0
    ex_cnt = 0
    sx_levels = Counter()
    sx_where_missing = 0
    shape_cnt = Counter()
    type_cnt = Counter()
    rule_cnt = Counter()
    nofb_dirs = Counter()
    per_file = defaultdict(lambda: {"except": 0, "bare": 0, "nofb": 0, "dbg": 0, "sx": 0, "fb": 0, "ex": 0})
    details = []
    parse_err = []

    for fp in files:
        try:
            with open(fp, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=fp)
        except (SyntaxError, UnicodeDecodeError) as e:
            silent_exc(e, where="tools/xingrui/silent_fail_scan.py::main.parse", level="debug")
            parse_err.append((fp, type(e).__name__))
            continue

        rel = os.path.relpath(fp, ROOT)
        _names = sx_names(tree)
        _pm = build_parent_map(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            total_except += 1
            per_file[rel]["except"] += 1

            # 类型
            if node.type is None:
                et = "<bare>"
                bare_cnt += 1
                per_file[rel]["bare"] += 1
            elif isinstance(node.type, ast.Name) and node.type.id == "BaseException":
                et = "BaseException"
                bare_cnt += 1
                per_file[rel]["bare"] += 1
            else:
                et = ast.unparse(node.type)
            type_cnt[et] += 1

            fq = func_qualname(node, _pm)
            shp = body_shape(node.body)
            state, lv, rule = has_feedback(node.body, _names)

            if state == "ok":
                continue

            if state == "silent_exc":
                sx_cnt += 1
                per_file[rel]["sx"] += 1
                sx_levels[lv] += 1
                _has_where, _where_call_line = where_given((node.body, _names))
                if not _has_where:
                    sx_where_missing += 1
                details.append({
                    "file": rel, "line": (_where_call_line or node.lineno),
                    "except_type": et, "func": fq,
                    "kind": "silent_exc", "level": lv, "has_where": _has_where,
                })
                continue

            if state == "debug_only":
                dbg_cnt += 1
                per_file[rel]["dbg"] += 1
                rule_cnt[rule] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "func": fq, "kind": "debug_only", "shape": shp, "rule": rule,
                })
                continue

            if state == "feedback":
                # ★493.182：别名 / 返回值 / 转调 / 自举兜底 —— 已有反馈，不算裸吞
                fb_cnt += 1
                per_file[rel]["fb"] += 1
                rule_cnt[rule.split(":")[0]] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "func": fq, "kind": "feedback", "shape": shp, "rule": rule,
                })
                continue

            # state == "none"：往下逐级豁免
            if (rel, node.lineno) in _cfp_exclude:
                # ★493.161 刀1（修订）：CSV 明确标为 C-FP（已有反馈的封装调用）⇒
                #   归 debug_only，不计入"真裸吞"。精确到 (file,line)，不再按 call 名。
                dbg_cnt += 1
                per_file[rel]["dbg"] += 1
                rule_cnt["cfp_excluded"] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "func": fq, "kind": "debug_only", "shape": shp,
                    "cfp_excluded": True,
                })
                continue

            _ex = exempt_hit(_exempt, rel, fq, et, shp)
            if _ex is not None:
                # ★493.182：永久豁免白名单命中 —— 既不算裸吞也不报 rot，单独计 exempt
                ex_cnt += 1
                per_file[rel]["ex"] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "func": fq, "kind": "exempt", "shape": shp,
                    "exempt_class": _ex.get("class"), "exempt_reason": _ex.get("reason"),
                })
                continue

            nofb_cnt += 1
            shape_cnt[shp] += 1
            per_file[rel]["nofb"] += 1
            nofb_dirs[top_bucket(rel)] += 1
            details.append({
                "file": rel, "line": node.lineno, "except_type": et,
                "func": fq, "kind": "no_feedback", "shape": shp,
            })

    print(f"扫描生产 .py：{len(files)} 个（解析失败 {len(parse_err)}）")
    print(f"except 子句总数：{total_except}")
    print(f"  过宽捕获（裸/BaseException）：{bare_cnt}")
    print(f"  ★真裸吞（无任何机制）：{nofb_cnt}   {dict(shape_cnt)}")
    print(f"  ★只有 debug 日志（生产不可见）：{dbg_cnt}")
    print(f"  ★走 silent_exc：{sx_cnt}   按 level：{dict(sx_levels)}   缺 where：{sx_where_missing}")
    print(f"  ★493.182 已识别为有反馈（别名/返回值/转调/兜底）：{fb_cnt}   {dict(rule_cnt)}")
    print(f"  ★493.182 永久豁免命中：{ex_cnt}   （白名单 {_exempt_p}，{len(_exempt)} 条）")
    print(f"  合计需要关注：{nofb_cnt + dbg_cnt + sx_cnt}")
    if nofb_dirs:
        print("\n真裸吞按顶层目录：")
        for k, v in nofb_dirs.most_common():
            print(f"  {v:5d}  {k}")

    print("\nTop except 类型：")
    for k, v in type_cnt.most_common(12):
        print(f"  {v:5d}  {k}")

    ranked = sorted(per_file.items(), key=lambda kv: (kv[1]["nofb"] + kv[1]["dbg"]), reverse=True)
    print(f"\nTop {top_n} 文件（按 真裸吞+debug_only 排序）：")
    print(f"{'nofb':>5} {'dbg':>5} {'sx':>5} {'fb':>5} {'bare':>5} {'except':>7}  文件")
    for rel, s in ranked[:top_n]:
        if s["nofb"] + s["dbg"] == 0:
            break
        print(f"{s['nofb']:5d} {s['dbg']:5d} {s['sx']:5d} {s['fb']:5d} {s['bare']:5d} {s['except']:7d}  {rel}")

    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({
            "scanned_files": len(files),
            "parse_errors": parse_err,
            "except_total": total_except,
            "bare_except": bare_cnt,
            "no_feedback": nofb_cnt,
            "debug_only": dbg_cnt,
            "silent_exc_calls": sx_cnt,
            "silent_exc_levels": dict(sx_levels),
            "silent_exc_where_missing": sx_where_missing,
            "feedback_recognized": fb_cnt,
            "feedback_rules": dict(rule_cnt),
            "exempt_count": ex_cnt,
            "exempt_file": _exempt_p,
            "no_feedback_dirs": dict(nofb_dirs),
            "shape": dict(shape_cnt),
            "except_types": dict(type_cnt),
            "details": details,
        }, f, ensure_ascii=False, indent=1)
    print(f"\n明细已写：{out_json}（{len(details)} 条）")


if __name__ == "__main__":
    main()
