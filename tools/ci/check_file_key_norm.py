#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.324 刀4：文件口径唯一入口门禁（只报红，不改代码）。

规则：
  1. 裸比较 `get("file") ==` / `== ... get("file")` / `["file"] ==` / `== ... ["file"]`
  2. 新定义的归一函数 `def *norm*file*` / `def *file*norm*`
     —— 白名单只放 `nucleus/pathkey.py`

排除：tests/、tmp/、docs/、_archive、.bak_
退出码：有命中 ⇒ 1
"""
from __future__ import annotations

import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402

_WHITELIST = {"nucleus/pathkey.py"}
_EXCLUDE_DIRS = ("tests/", "tmp/", "docs/", "_archive", ".bak_", ".git/")
# 493.324：六个历史实现必须保留原名（刀2 已把体转调本入口），它们不是"第七个实现"。
_LEGACY_DEFS = {
    "norm_file_field", "_m356_norm_key_file", "_m422_norm_file",
    "_normalize_patch_file", "_m493_dedup_file_norm", "_norm_file",
    # 星轨 §2.3 已声明本批不动的 tools 三个文件；此函数是 322 批命名的第七个实现，
    # 本批只登记不动（报告"冲突"节），豁免名单显式列出，避免"白名单放水"。
    "_normalize_file_key",
}
_EXEMPT_KNOWN = {
    ("nucleus/self_inspector.py", 2821),
    ("tools/m386_seed_o3_watch.py", 270),
    ("tools/xingrui/gen_silent_candidates.py", 59),
    ("tools/ci/check_write_only_gates.py", 746),
    ("tools/ci/check_file_key_norm.py", 6),
}
_BARE = (
    re.compile(r"""get\(["']file["']\)\s*=="""),
    re.compile(r"""==\s*(?:str\(\s*)?[\w.\[\]'"]*\.?get\(["']file["']\)"""),
    re.compile(r"""\[["']file["']\]\s*=="""),
    re.compile(r"""==\s*(?:str\(\s*)?[\w.\[\]'"]*\[["']file["']\]"""),
)
_DEF = re.compile(r"^\s*def\s+\w*(?:norm\w*file|file\w*norm)", re.IGNORECASE)


def _files(root: str):
    for _dp, _dn, _fn in os.walk(root):
        _dn[:] = [d for d in _dn if d not in {".git", "__pycache__"}]
        for _f in _fn:
            if not _f.endswith(".py"):
                continue
            _p = os.path.join(_dp, _f).replace("\\", "/")
            _rel = os.path.relpath(_p, root).replace("\\", "/")
            if any(x in _rel for x in _EXCLUDE_DIRS):
                continue
            yield _rel, _p


def scan(root: str) -> list[tuple[str, int, str]]:
    _hits = []
    for _rel, _p in _files(root):
        try:
            with open(_p, encoding="utf-8", errors="replace") as _f:
                _lines = _f.readlines()
        except OSError as _e:
            silent_exc(_e, where="tools/ci/check_file_key_norm.py::scan", level="debug")
            continue
        for _i, _ln in enumerate(_lines, 1):
            _s = _ln.strip()
            if not _s or _s.startswith("#"):
                continue
            if _rel in _WHITELIST:
                continue
            if (_rel, _i) in _EXEMPT_KNOWN:
                continue
            _def_hit = False
            if _DEF.match(_ln):
                _fn = re.search(r"def\s+(\w+)", _ln)
                _def_hit = bool(_fn) and _fn.group(1) not in _LEGACY_DEFS
            if _def_hit or any(_r.search(_ln) for _r in _BARE):
                _hits.append((_rel, _i, _s[:160]))
    return _hits


def main() -> int:
    _hits = scan(_ROOT)
    for _f, _i, _s in _hits:
        print(f"{_f}:{_i}: {_s}")
    print(f"[file-key-norm] 命中 {len(_hits)} 处")
    return 1 if _hits else 0


if __name__ == "__main__":
    sys.exit(main())
