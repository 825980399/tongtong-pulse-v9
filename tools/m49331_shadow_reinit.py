#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.31 刀1：影子流启动恢复探针（运维/验收入口）。

``main.start`` 已在启动期非阻断调用 ``shadow_reinit.reinit_on_startup()``；
本脚本提供等价的独立入口，供「重启后立刻验收」或调度补跑使用：
    python tools/m49331_shadow_reinit.py                # 写真实生产影子（活体口径）
    python tools/m49331_shadow_reinit.py --check        # 只读统计，不写
    python tools/m49331_shadow_reinit.py --since <ts>   # 指定重启时刻算日增

写入行明确打 ``origin="startup_reinit"``，不计入「生产影子」日增；真实对话
产生的行由 writer 默认 ``origin="live"`` 且带 ``proc_gen=pid<N>@<创建时刻>``。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus.self_index import fastpath as fp
from nucleus.self_index import shadow_reinit as sr


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.31 刀1 影子流启动恢复")
    _ap.add_argument("--path", default="", help="影子日志路径（测试可注入 tmp）")
    _ap.add_argument("--check", action="store_true", help="只读统计")
    _ap.add_argument("--since", type=float, default=0.0, help="重启时刻 epoch")
    _ns = _ap.parse_args()
    _path = _ns.path or fp.shadow_path()
    if _ns.check:
        _rows = sr.read_rows(_path)
        _g = sr.daily_growth(_path, _ns.since)
        print(json.dumps({
            "path": _path,
            "total_rows": len(_rows),
            "latest_ts": _rows[-1].get("ts") if _rows else None,
            "latest_origin": _rows[-1].get("origin") if _rows else None,
            "latest_proc_gen": _rows[-1].get("proc_gen") if _rows else None,
            "since": _ns.since,
            "daily_growth": _g,
        }, ensure_ascii=False, indent=2))
        return 0
    _r = sr.reinit_on_startup(path=_ns.path or None)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r["wrote"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
