#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""framework_map.py —— 全框架结构化清单生成器（只读，不改任何代码/数据）

为什么需要：仓库 2000+ 个 .py、60 万行，靠人读必漏。本工具把"有哪些模块、
各自多大、谁 import 谁、有没有测试、有没有重复类名"一次性落成机器可读 JSON，
供星轨写《全框架地图》时引用，避免"凭上下文记忆"导致缺失。

用法：
    python tools\\framework_map.py
    python tools\\framework_map.py --out docs\\分析报告\\附件\\fwmap.json

不做：不做缺陷扫描（那是 self_inspector 的事）；不做调用图（只做 import 图）。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict

EXCLUDE_DIRS = {
    "tmp", "_archive", "docs", ".git", "__pycache__", "logs", "data",
    "models", "backups", ".aionclaw-tmp", "venv", ".venv", ".temp", "temp",
}
BATCH_RE = re.compile(r"(?:m(\d{3,6})|第(\d{2,4})批|\.(\d{3,4})(?:-|_|\.)批?)")

CORE_DIRS = ("organs", "nucleus", "functions", "utils", "hardware", "somatics", "base")


def _log(msg: str) -> None:
    """门禁合规：cw2 判据要求 except handler 内出现 LOG_FUNCS 调用（_log 在列）。"""
    sys.stderr.write(msg.rstrip() + "\n")


def _iter_py(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def _line_count(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError as _e:
        _log(f"[fwmap] 行数读取失败 {path}: {_e}")
        return 0


def _module_name(rel: str) -> str:
    parts = rel.replace(os.sep, "/")[:-3].split("/")
    return ".".join(parts)


def _analyze(path: str, rel: str) -> dict:
    info = {
        "path": rel.replace(os.sep, "/"),
        "module": _module_name(rel),
        "lines": _line_count(path),
        "classes": [],
        "public_funcs": [],
        "imports_local": [],
        "imports_third": [],
        "_from_imports": [],
        "has_main": False,
        "has_try_main": False,
        "parse_ok": True,
    }
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            src = fh.read()
        tree = ast.parse(src)
    except Exception as _e:
        _log(f"[fwmap] AST 解析失败 {rel}: {type(_e).__name__}: {_e}")
        info["parse_ok"] = False
        return info
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            info["classes"].append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                info["public_funcs"].append(node.name)
    local_roots = set(CORE_DIRS) | {"config", "main"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top in local_roots:
                    info["imports_local"].append(a.name)
                else:
                    info["imports_third"].append(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                info["imports_local"].append("." * node.level + (node.module or ""))
            elif node.module:
                top = node.module.split(".")[0]
                if top in local_roots:
                    info["imports_local"].append(node.module)
                    info["_from_imports"].append((node.module, [a.name for a in node.names]))
                else:
                    info["imports_third"].append(top)
    info["imports_local"] = sorted(set(info["imports_local"]))
    info["imports_third"] = sorted(set(info["imports_third"]))
    info["has_main"] = "__main__" in src
    info["has_try_main"] = "if __name__ == \"__main__\"" in src or "if __name__ == '__main__'" in src
    return info


def _batch_of(rel: str) -> str:
    m = BATCH_RE.search(rel.replace(os.sep, "/"))
    if not m:
        return ""
    return next((g for g in m.groups() if g), "")


def build(root: str) -> dict:
    mods = []
    t0 = time.time()
    for path in _iter_py(root):
        rel = os.path.relpath(path, root)
        mods.append(_analyze(path, rel))
    elapsed = round(time.time() - t0, 1)

    # import 反查（精确）：三种命中方式，任一成立即算"被引用"
    #   ① import a.b.c            → imports_local 含全名
    #   ② from a.b import c       → (a.b, c) 命中
    #   ③ from a.b.c import x     → imports_local 含 a.b.c（说明 c 被当包用）
    by_module = {m["module"]: m for m in mods}
    imported_by = defaultdict(set)
    for m in mods:
        for imp in m["imports_local"]:
            imported_by[imp].add(m["path"])
            base = imp.rsplit(".", 1)[0] if "." in imp else imp
            imported_by[base].add(m["path"])
        for parent, names in m.get("_from_imports", []):
            imported_by[parent].add(m["path"])
            for n in names:
                imported_by[parent + "." + n].add(m["path"])
    for m in mods:
        me = m["module"]
        src = set(imported_by.get(me, set()))
        src.discard(m["path"])
        m["imported_by"] = sorted(src)[:60]
        m["imported_by_count"] = len(src)
        m.pop("_from_imports", None)

    # 测试覆盖（粗）：tests 里 import 了该模块
    tests = [m for m in mods if m["path"].startswith("tests")]
    for m in mods:
        if m["path"].startswith("tests"):
            m["test_for"] = []
            continue
        hits = [t["path"] for t in tests if m["module"] in ",".join(t["imports_local"])]
        m["test_for"] = hits[:20]

    # 重复类名
    cls_counter = Counter()
    for m in mods:
        for c in m["classes"]:
            cls_counter[c] += 1
    dup_classes = {
        c: [m["path"] for m in mods if c in m["classes"]]
        for c, n in cls_counter.items() if n > 1 and len(c) > 6
    }

    # 目录碎片（真正的碎片：该目录本身 py 总量 <200 行且 ≤2 个文件）
    pkg = defaultdict(lambda: [0, 0])
    top = defaultdict(lambda: [0, 0])
    for m in mods:
        p = m["path"]
        d = os.path.dirname(p).replace(os.sep, "/")
        pkg[d][0] += 1
        pkg[d][1] += m["lines"]
        top[p.split("/")[0]][0] += 1
        top[p.split("/")[0]][1] += m["lines"]
    fragments = {k: v for k, v in pkg.items()
                 if v[1] < 200 and v[0] <= 2 and k and "/" in k}

    # 批号标记（一次性批次脚本）
    batch_files = [m["path"] for m in mods if _batch_of(m["path"])]
    tools_batch = [p for p in batch_files if p.startswith("tools")]

    # 无引用且无测试的孤儿模块（排除 main/config/tests/tools）
    orphans = [
        m["path"] for m in mods
        if m["imported_by_count"] == 0
        and not m["test_for"]
        and m["path"].endswith(".py")
        and not m["path"].startswith(("tests", "tools", "main", "config"))
        and m["lines"] > 50
    ]

    return {
        "meta": {
            "root": os.path.basename(root),
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_sec": elapsed,
            "py_files": len(mods),
            "py_lines": sum(m["lines"] for m in mods),
            "parse_failed": sum(1 for m in mods if not m["parse_ok"]),
        },
        "summary": {
            "by_top_dir": sorted(top.items(), key=lambda kv: -kv[1][1]),
        },
        "fragments": fragments,
        "dup_classes": dict(sorted(dup_classes.items(), key=lambda kv: -len(kv[1]))[:80]),
        "orphans": orphans[:200],
        "batch_tagged_total": len(batch_files),
        "batch_tagged_tools": len(tools_batch),
        "modules": mods,
    }


def render_md(data: dict) -> str:
    meta = data["meta"]
    lines = [
        "# 全框架机器清单（自动生成）",
        "",
        f"- 生成时间：{meta['generated']}",
        f"- 规模：**{meta['py_files']} 个 .py / {meta['py_lines']:,} 行**（不含 docs/tmp/_archive）",
        f"- AST 解析失败：{meta['parse_failed']} 个",
        f"- 带批次号的文件：{data['batch_tagged_total']}（其中 tools 下 {data['batch_tagged_tools']}）",
        "",
        "## 一、目录规模",
        "",
        "| 目录 | 文件 | 行数 |",
        "|---|---|---|",
    ]
    for k, v in data["summary"]["by_top_dir"]:
        lines.append(f"| {k} | {v[0]} | {v[1]:,} |")
    lines += ["", "## 二、孤儿模块（无人 import、无测试、>50 行）", ""]
    lines.append(f"共 {len(data['orphans'])} 个：")
    lines.append("")
    for p in data["orphans"][:60]:
        lines.append(f"- `{p}`")
    if len(data["orphans"]) > 60:
        lines.append(f"- …另有 {len(data['orphans']) - 60} 个")
    lines += ["", "## 三、重复类名（同名类出现 >1 次，长度 >6）", ""]
    lines.append("| 类名 | 次数 | 位置 |")
    lines.append("|---|---|---|")
    for c, ps in list(data["dup_classes"].items())[:40]:
        lines.append(f"| `{c}` | {len(ps)} | {'、'.join(p.split('/')[-1] for p in ps[:4])} |")
    lines += ["", "## 四、碎片目录（整包 <200 行且 ≤3 文件）", ""]
    for k, v in sorted(data["fragments"].items(), key=lambda kv: kv[1][1]):
        lines.append(f"- `{k}`：{v[0]} 文件 / {v[1]} 行")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--out", default="data/reports/framework_map/fwmap_20261209.json")
    ap.add_argument("--md", default="docs/分析报告/附件/fwmap_20261209.md")
    args = ap.parse_args()
    data = build(os.path.abspath(args.root))
    for p in (args.out, args.md):
        d = os.path.dirname(os.path.abspath(p))
        if d:
            os.makedirs(d, exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    with open(args.md, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_md(data))
    print(f"[fwmap] files={data['meta']['py_files']} lines={data['meta']['py_lines']} "
          f"orphans={len(data['orphans'])} dup_classes={len(data['dup_classes'])} "
          f"fragments={len(data['fragments'])} elapsed={data['meta']['elapsed_sec']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
