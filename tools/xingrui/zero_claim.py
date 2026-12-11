# -*- coding: utf-8 -*-
"""zero_claim.py · 星轨自用：报"零结论"之前必须先跑的覆盖性校验器。

为什么有这个工具
----------------
2026-12-11 第五次同类错：我在 311 委托书里写"四个推理零件全库 0 import"，
真实是 2 个已装在用、2 个装了空转。错因不是手滑，是**把"我没找到"当成"不存在"**：
  - glob 只扫了 nucleus/ 和 main.py，**漏了 organs/**（扫描面不全）
  - 正则只匹配 `import X`，**漏了 `from ...X import Y`**（口径不全）

从实验科学借两个概念堵住它：
  1. **扫描面快照**：先打印"我到底扫了什么"，而不是让读者猜。
  2. **阳性对照**：报 0 之前，先用一个"确定存在"的样本跑同一条命令；
     它必须命中，否则说明命令/路径本身就是坏的，0 无意义。

用法
----
    # 核 import（AST 双写法：import X / from ... import X）
    python tools/xingrui/zero_claim.py --ast-import StrategySelector \
        --dirs organs,nucleus --root . --positive SelfCorrector

    # 核文本正则
    python tools/xingrui/zero_claim.py --pattern "should_multi_route" \
        --dirs organs,nucleus --root . --positive "\\\\.correct\\\\(""

    # 声明"我认为该扫到哪些目录"，工具检查是否真的扫到
    python tools/xingrui/zero_claim.py --pattern "xxx" --root . \
        --dirs organs,nucleus --expect-dirs organs,nucleus,main.py

退出码：0 = 零结论可采信（且阳性对照通过）；1 = 零结论不可采信；2 = 内部错误。

边界：**只读**。不写任何文件，不碰 data/。
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".mypy_cache"}
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _log(msg: str) -> None:
    sys.stderr.write("[zero_claim] " + msg + "\n")


def collect_files(root: str, parts: list[str], ext: str) -> list[str]:
    """按 --dirs 收集待扫文件。parts 每项可以是目录名，也可以是根下单个文件名。"""
    out: list[str] = []
    for part in parts:
        p = os.path.join(root, part)
        if os.path.isfile(p):
            if p.endswith(ext):
                out.append(p)
            continue
        if not os.path.isdir(p):
            _log("路径不存在，已跳过: " + p)
            continue
        for dp, dn, fn in os.walk(p):
            dn[:] = [d for d in dn if d not in _SKIP_DIRS and not d.startswith(".")]
            for f in fn:
                if f.endswith(ext):
                    out.append(os.path.join(dp, f))
    return sorted(set(out))


def scan_surface(files: list[str], root: str) -> dict[str, int]:
    """扫描面快照：按"顶层目录/根文件"聚合文件数。"""
    surf: dict[str, int] = {}
    root_norm = os.path.normcase(os.path.abspath(root))
    for f in files:
        rel = os.path.relpath(os.path.abspath(f), root_norm).replace("\\", "/")
        head = rel.split("/")[0] if "/" in rel else rel
        surf[head] = surf.get(head, 0) + 1
    return surf


def ast_imports(text: str, module: str) -> list[int]:
    """AST 双写法命中：`import X` / `import a.X` / `from ... import X`。返回行号列表。"""
    hits: list[int] = []
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        _log(f"AST 解析失败，该文件按 0 命中处理: {e!r}")
        return hits
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                tail = a.name.split(".")[-1]
                if tail == module:
                    hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            # 同一行只记一次：`from a.b.X import Y` 里模块尾名和导入项可能都是 X，
            # 早期版本会重复计数（2026-12-11 首跑即暴露：ContradictionResolver 4 处实为 2 处）。
            _hit = False
            for a in node.names:
                if a.name == module:
                    _hit = True
                    break
            if not _hit and node.module:
                if node.module.split(".")[-1] == module:
                    _hit = True
            if _hit:
                hits.append(node.lineno)
    return hits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="报零结论前的覆盖性校验（星轨自用，只读）")
    ap.add_argument("--root", default=_REPO_ROOT, help="仓库根，默认本仓")
    ap.add_argument("--dirs", default="organs,nucleus",
                    help="扫描面，逗号分隔；每项可为目录名或根下文件名，默认 organs,nucleus")
    ap.add_argument("--ext", default=".py", help="文件后缀，默认 .py")
    ap.add_argument("--pattern", default="", help="文本正则（与 --ast-import 二选一）")
    ap.add_argument("--ast-import", dest="ast_import", default="",
                    help="按 AST 核某模块的 import（自动覆盖 import X 与 from ... import X）")
    ap.add_argument("--positive", default="",
                    help="阳性对照：一个确定存在的样本（对 --pattern 是正则，对 --ast-import 是模块名）")
    ap.add_argument("--expect-dirs", dest="expect_dirs", default="",
                    help="声明'我认为该扫到这些'，逗号分隔；工具检查是否真的在扫描面里")
    ap.add_argument("--limit", type=int, default=40, help="明细最多打印条数")
    args = ap.parse_args(argv)

    if not args.pattern and not args.ast_import:
        sys.stderr.write("必须给 --pattern 或 --ast-import 之一\n")
        return 2

    root = os.path.abspath(args.root)
    parts = [x.strip() for x in args.dirs.split(",") if x.strip()]
    files = collect_files(root, parts, args.ext)
    if not files:
        sys.stderr.write("扫描面为空，零结论无意义\n")
        return 2

    surf = scan_surface(files, root)

    # 1) 扫描面快照
    print("=== 扫描面（我实际扫了什么）===")
    for k in sorted(surf):
        print(f"  {k:<24} {surf[k]:>6} 文件")
    print(f"  合计 {len(files)} 文件 / 声明面 {','.join(parts)}")

    # 2) 期望覆盖检查
    ok_cover = True
    if args.expect_dirs:
        expects = [x.strip() for x in args.expect_dirs.split(",") if x.strip()]
        print("\n=== 期望覆盖检查 ===")
        for e in expects:
            got = surf.get(e, 0)
            if got:
                print(f"  [OK]   {e:<22} 已覆盖（{got} 文件）")
            else:
                print(f"  [MISS] {e:<22} **没扫到**——零结论不可采信")
                ok_cover = False

    # 3) 主体命中
    hits: list[tuple[str, int, str]] = []
    if args.ast_import:
        for f in files:
            try:
                text = open(f, encoding="utf-8", errors="ignore").read()
            except OSError as e:
                _log(f"读取失败 {f}: {e!r}")
                continue
            for ln in ast_imports(text, args.ast_import):
                hits.append((f, ln, f"{args.ast_import} @ L{ln}"))
        label = f"AST import {args.ast_import}"
    else:
        try:
            rx = re.compile(args.pattern)
        except re.error as e:
            sys.stderr.write(f"正则非法: {e}\n")
            return 2
        for f in files:
            try:
                text = open(f, encoding="utf-8", errors="ignore").read()
            except OSError as e:
                _log(f"读取失败 {f}: {e!r}")
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append((f, i, line.strip()[:120]))
        label = f"正则 {args.pattern!r}"

    print(f"\n=== 主体命中：{label} ===")
    print(f"  命中 {len(hits)} 处")
    for f, ln, snip in hits[: args.limit]:
        print(f"  {os.path.relpath(f, root)}:{ln}  {snip}")
    if len(hits) > args.limit:
        print(f"  ...（其余 {len(hits) - args.limit} 处省略）")

    # 4) 阳性对照
    pos_ok = True
    if args.positive:
        print("\n=== 阳性对照（命令本身有效吗）===")
        if args.ast_import:
            n_pos = 0
            for f in files:
                try:
                    text = open(f, encoding="utf-8", errors="ignore").read()
                except OSError as e:
                    _log(f"阳性对照读取失败 {f}: {e!r}")
                    continue
                n_pos += len(ast_imports(text, args.positive))
            print(f"  对照样本 {args.positive!r} 命中 {n_pos} 处")
            pos_ok = n_pos > 0
        else:
            try:
                prx = re.compile(args.positive)
            except re.error as e:
                sys.stderr.write(f"阳性对照正则非法: {e}\n")
                return 2
            n_pos = 0
            for f in files:
                try:
                    text = open(f, encoding="utf-8", errors="ignore").read()
                except OSError as e:
                    _log(f"阳性对照读取失败 {f}: {e!r}")
                    continue
                n_pos += sum(1 for line in text.splitlines() if prx.search(line))
            print(f"  对照样本 {args.positive!r} 命中 {n_pos} 处")
            pos_ok = n_pos > 0
        print("  [OK]   命令有效" if pos_ok else
              "  [FAIL] 对照样本都没命中 ⇒ 命令/路径是坏的，主体命中 0 也不可信")

    # 5) 结论
    print("\n=== 结论 ===")
    verdict = True
    if not ok_cover:
        print("  [不可采信] 期望覆盖未满足：有声明要扫的地方实际没扫")
        verdict = False
    if not pos_ok:
        print("  [不可采信] 阳性对照失败：命令或路径有问题")
        verdict = False
    if verdict and len(hits) == 0:
        print("  [可采信·零] 扫描面已声明、对照有效，可以写'0 命中'")
    elif verdict:
        print(f"  [可采信·非零] 命中 {len(hits)} 处")
    print("\n提示：把这个输出原文贴进报告，不要再凭记忆复述数字。")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
