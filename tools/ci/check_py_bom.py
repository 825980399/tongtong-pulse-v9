#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.299 刀5：BOM 门禁——暂存/全库的 .py 不许以 UTF-8 BOM（EF BB BF）开头。

为何要门禁：298 刀2/刀3 用 `utf-8-sig` 写文件，给三个 .py 带上 BOM；
`test_m411` 这类"utf-8 读 + ast.parse"的用例直接报 U+FEFF。靠人记不如靠钩子拦。

用法：
  python tools/ci/check_py_bom.py            # 只查 git 暂存的 .py（pre-commit 用）
  python tools/ci/check_py_bom.py --all      # 全库扫（排除 tmp/、.git/、__pycache__/）
纯 stdlib，不引第三方。命中即 exit 1 并逐条打印路径。
"""
from __future__ import annotations

import os
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_BOM = b"\xef\xbb\xbf"
_SKIP_DIRS = {"tmp", ".git", "__pycache__", ".temp", "node_modules"}


def _repo_root() -> str:
    _here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(_here))


def _staged() -> list[str]:
    try:
        _r = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM", "--", "*.py"],
            cwd=_repo_root(), capture_output=True, text=True, encoding="utf-8", errors="replace")
    except Exception as _e:
        print(f"[BOM] 读取暂存列表失败: {type(_e).__name__}: {_e}", file=sys.stderr)
        return []
    if _r.returncode != 0:
        return []
    return [x for x in _r.stdout.splitlines() if x.strip().endswith(".py")]


def _all_py() -> list[str]:
    _root = _repo_root()
    _out = []
    for _dir, _dirs, _files in os.walk(_root):
        _dirs[:] = [d for d in _dirs if d not in _SKIP_DIRS]
        for _f in _files:
            if _f.endswith(".py"):
                _out.append(os.path.join(_dir, _f))
    return _out


def _has_bom(path: str) -> bool:
    try:
        with open(path, "rb") as _f:
            return _f.read(3) == _BOM
    except OSError as _e:
        silent_exc(_e, where="tools/ci/check_py_bom.py::_has_bom", level="debug")
        return False


def main(argv: list[str]) -> int:
    _root = _repo_root()
    _all = "--all" in argv
    _paths = _all_py() if _all else _staged()
    _bad = []
    for _p in _paths:
        _full = _p if os.path.isabs(_p) else os.path.join(_root, _p)
        if _has_bom(_full):
            _bad.append(os.path.relpath(_full, _root).replace(os.sep, "/"))
    if _bad:
        print(f"[BOM] 以下 .py 以 UTF-8 BOM(EF BB BF) 开头（{len(_bad)} 个）：", file=sys.stderr)
        for _b in _bad:
            print(f"  - {_b}", file=sys.stderr)
        return 1
    print(f"[BOM] OK：{'全库' if _all else '暂存'} {len(_paths)} 个 .py 均无 BOM")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
