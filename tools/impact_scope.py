# -*- coding: utf-8 -*-
"""493.279：impact_scope 薄壳（零业务逻辑）。"""
import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_inspector import SelfInspector  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="493.279 影响面扫描（定义/调用/被调/测试/配置/文档/活账）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbol", help="符号名")
    g.add_argument("--file", dest="file_path", help="文件路径")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--kind", default="auto", help="auto/symbol/file/point")
    a = ap.parse_args()
    target = a.symbol or a.file_path
    # 轻实例：只读扫描，不启 SelfInspector 的后台扫描线程（命令需 <3s）
    ins = SelfInspector.__new__(SelfInspector)
    ins._project_root = _ROOT
    ins._excluded_dirs = ["__pycache__", ".git", "logs", "data", "models", "backups", "tmp"]
    res = ins.impact_scope(target, kind=a.kind)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    print(res.get("summary", ""))
    for k in ("definition", "callers", "callees", "tests", "configs", "docs", "ledger"):
        print(f"\n[{k}] {len(res.get(k) or [])}")
        for item in (res.get(k) or []):
            print(" ", item)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
