# -*- coding: utf-8 -*-
"""
silent_fail_scan.py —— 全仓「静默失败」扫描（星轨自用，只读）

口径（三层，逐层收紧）：
  L1  bare_any      : 所有 except 子句（基线）
  L2  bare_except   : `except:` / `except BaseException:` —— 捕获过宽
  L3  no_feedback   : except 体内**没有任何反馈通道**（无 raise / log / print / emit / record / sys.exit）
        细分  pass_only      : 体只有 pass
              return_only    : 体只有 return（吞掉后返回默认值）
              continue_only  : 体只有 continue/break（循环内吞）
              other          : 其他无反馈
  L4  debug_only    : 体里有 log，但**只有 debug 级**（生产默认不输出）

输出：
  stdout 摘要 + top 文件
  data/reports/m493122_silent_fail_scan.json  （明细，供后续派单/抽查）

用法：
  python tools/xingrui/silent_fail_scan.py [--top 40] [--json path]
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
#   名单取自烛微 156 报告 §一（125 条 C-FP 的封装名，归一化后无前导下划线）。
LOG_WRAPPER_ATTRS = {
    "log_debug", "log_ignored_exception", "note_drop", "m450_log_exc",
    "m363_exc_note", "note_semantic_failure", "write_audit", "log_error",
    "log_safe", "log_rollover_cfg_error", "write_output", "m360_rollover_note",
    "log_line", "m344_note_tree_dropped", "m49366_safe_print",
    "record_consume_result", "record_protocol_event", "noise_reduce",
}

PRINT_NAMES = {"print"}
EXIT_ATTRS = {"exit", "fail", "abort"}


def iter_py_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        if any(p in dirpath for p in SKIP_PATH_PARTS):
            continue
        for fn in filenames:
            if fn.endswith(".py"):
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


def where_given(body) -> tuple[bool, int | None]:
    """★493.147 刀1：判断 handler body 里 silent_exc 的 where 是否给了。

    Returns:
        ``(has_where, first_call_line)`` —— 一个 handler 内多个 silent_exc 时
        取**第一个 call 行**（找不到 call 时为 None）。

    两条路径任一命中即 True：
      ① 位置参数 ``silent_exc(e, "x")`` / ``silent_exc(_t, f"...")`` / ``"x " + name``
      ② 关键字 ``where=``（值经 `_where_nonempty` 判定）
    """
    _has = False
    _line: int | None = None
    for _stmt in (body or []):
        for n in ast.walk(_stmt):
            if not (isinstance(n, ast.Call)
                    and norm(call_name(n)) in ("silent_exc", "silent_except")):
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

    载荷事实（星轨逐条核验 553 明细后的真实分布）：
      480 已填（473 位置参数 + 7 行漂移）/ 63 动态 where 有值
      （f-string 33 + 字符串拼接 29 + 跨行 1）/ 2 位置参数 f-string /
      8 真无 where（生产 lif_shadow 1 + tools stdp_experiment 7）。

    旧口径只认「关键字 where= 且 ast.Constant 字面量」⇒ 545 条误报。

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


def has_feedback(body):
    """体内是否存在反馈通道。
    返回 (state, level)：
      state = "ok"        有 raise / 非 debug 日志 / print / exit
              "silent_exc" 走了 silent_exc（level 参数决定可见度）
              "debug_only" 只有 debug 级日志
              "none"       完全无反馈
    """
    dbg_seen = False
    sx_level = None
    for stmt in body:
        for n in ast.walk(stmt):
            if isinstance(n, ast.Raise):
                return "ok", None
            if isinstance(n, ast.Call):
                nm = call_name(n)
                nnm = norm(nm)
                if nnm in ("silent_exc", "silent_except"):
                    lv = "debug"
                    for k in n.keywords:
                        if k.arg == "level" and isinstance(k.value, ast.Constant):
                            lv = str(k.value.value)
                    sx_level = lv
                    continue
                if nnm in PRINT_NAMES or nnm in EXIT_ATTRS:
                    return "ok", None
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
                        return "ok", None
                    dbg_seen = True
    if sx_level is not None:
        return "silent_exc", sx_level
    return ("debug_only", None) if dbg_seen else ("none", None)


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


def _load_cfp_exclude(csv_path: str | None = None) -> set:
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
    _out: set = set()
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


def main():
    top_n = 40
    out_json = os.path.join(ROOT, "data", "reports", "m493122_silent_fail_scan.json")
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--top" and i + 1 < len(args):
            top_n = int(args[i + 1])
        if a == "--json" and i + 1 < len(args):
            out_json = args[i + 1]

    files = list(iter_py_files(ROOT))
    # ★493.161 刀1（修订）：C-FP 精确排除（125 条，读 CSV 的 (file,line)）
    _cfp_exclude = _load_cfp_exclude()
    total_except = 0
    bare_cnt = 0
    nofb_cnt = 0
    dbg_cnt = 0
    sx_cnt = 0
    sx_levels = Counter()
    sx_where_missing = 0
    shape_cnt = Counter()
    type_cnt = Counter()
    per_file = defaultdict(lambda: {"except": 0, "bare": 0, "nofb": 0, "dbg": 0, "sx": 0})
    details = []
    parse_err = []

    for fp in files:
        try:
            with open(fp, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=fp)
        except (SyntaxError, UnicodeDecodeError) as e:
            silent_exc(e, where="tools/xingrui/silent_fail_scan.py::main.209", level="debug")
            parse_err.append((fp, type(e).__name__))
            continue

        rel = os.path.relpath(fp, ROOT)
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

            state, lv = has_feedback(node.body)
            if state == "ok":
                continue
            if state == "silent_exc":
                sx_cnt += 1
                per_file[rel]["sx"] += 1
                sx_levels[lv] += 1
                # where 参数是否给了（★493.147 刀1：认位置参数 / f-string / 字符串拼接）
                _has_where, _where_call_line = where_given(node.body)
                if not _has_where:
                    sx_where_missing += 1
                details.append({
                    # ★493.147 刀1：line 记 call 行（一个 handler 多个 silent_exc 时取第一个）
                    "file": rel, "line": (_where_call_line or node.lineno),
                    "except_type": et,
                    "kind": "silent_exc", "level": lv, "has_where": _has_where,
                })
            elif state == "debug_only":
                dbg_cnt += 1
                per_file[rel]["dbg"] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "kind": "debug_only", "shape": body_shape(node.body),
                })
            elif (rel, node.lineno) in _cfp_exclude:
                # ★493.161 刀1（修订）：CSV 明确标为 C-FP（已有反馈的封装调用）⇒
                #   归 debug_only，不计入"真裸吞"。精确到 (file,line)，不再按 call 名。
                dbg_cnt += 1
                per_file[rel]["dbg"] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "kind": "debug_only", "shape": body_shape(node.body),
                    "cfp_excluded": True,
                })
            else:
                nofb_cnt += 1
                shp = body_shape(node.body)
                shape_cnt[shp] += 1
                per_file[rel]["nofb"] += 1
                details.append({
                    "file": rel, "line": node.lineno, "except_type": et,
                    "kind": "no_feedback", "shape": shp,
                })

    print(f"扫描生产 .py：{len(files)} 个（解析失败 {len(parse_err)}）")
    print(f"except 子句总数：{total_except}")
    print(f"  过宽捕获（裸/BaseException）：{bare_cnt}")
    print(f"  ★真裸吞（无任何机制）：{nofb_cnt}   {dict(shape_cnt)}")
    print(f"  ★只有 debug 日志（生产不可见）：{dbg_cnt}")
    print(f"  ★走 silent_exc：{sx_cnt}   按 level：{dict(sx_levels)}   缺 where：{sx_where_missing}")
    print(f"  合计需要关注：{nofb_cnt + dbg_cnt + sx_cnt}")
    print("\nTop except 类型：")
    for k, v in type_cnt.most_common(12):
        print(f"  {v:5d}  {k}")

    ranked = sorted(per_file.items(), key=lambda kv: (kv[1]["nofb"] + kv[1]["dbg"]), reverse=True)
    print(f"\nTop {top_n} 文件（按 真裸吞+debug_only 排序）：")
    print(f"{'nofb':>5} {'dbg':>5} {'sx':>5} {'bare':>5} {'except':>7}  文件")
    for rel, s in ranked[:top_n]:
        if s["nofb"] + s["dbg"] == 0:
            break
        print(f"{s['nofb']:5d} {s['dbg']:5d} {s['sx']:5d} {s['bare']:5d} {s['except']:7d}  {rel}")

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
            "shape": dict(shape_cnt),
            "except_types": dict(type_cnt),
            "details": details,
        }, f, ensure_ascii=False, indent=1)
    print(f"\n明细已写：{out_json}（{len(details)} 条）")


if __name__ == "__main__":
    main()
