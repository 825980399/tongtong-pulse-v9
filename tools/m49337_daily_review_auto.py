#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.37 刀1：每日复核生成 · 独立调度入口（Windows 计划任务 / 手动）。

背景：493.32 声称「已创建每日自动化」，但全仓搜不到 ``FREQ=DAILY`` / ``schtasks`` /
计划任务 的任何落地 —— 20261115 复核文件 09:52 仍未生成，3 天连续从今天断链。
本脚本提供**不依赖活体**的每日入口（活体内 ``tools/daily_rebuild.py`` 亦有同挂点，
重启后每日自动跑，双保险）：

  * 调 ``tools/m49331_daily_review.py`` 的 ``create_daily()`` 生成当天
    ``data/monitor/eval_review_YYYYMMDD.jsonl``（非 gold 轮转抽样，pending 待盲评）；
  * 追加 ``data/monitor/daily_review_run_log.jsonl`` 留痕（date/条数/路径/ok）；
  * 幂等：同一天重复跑按 id 去重，不重复、不改写历史日；
  * ``--self-check``：校验「当天」复核文件存在且 ≥10 条 pending（可接监控）。

用法：
    python tools/m49337_daily_review_auto.py                # 生成今天的复核文件
    python tools/m49337_daily_review_auto.py --date 20261115
    python tools/m49337_daily_review_auto.py --self-check   # 只校验今天是否已生成
Windows 计划任务：``tools/m49337_register_daily_task.ps1``（管理员执行一次，每日 09:00 触发）。
"""
import argparse
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from tools.m49331_daily_review import create_daily, review_path, _load_review  # noqa: E402

_LOG_REL = os.path.join("data", "monitor", "daily_review_run_log.jsonl")


def _log(result) -> None:
    _p = os.path.join(_ROOT, _LOG_REL)
    _d = os.path.dirname(_p)
    if _d:
        os.makedirs(_d, exist_ok=True)
    _rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "date": (result or {}).get("date"),
        "path": (result or {}).get("path"),
        "added": (result or {}).get("added"),
        "after": (result or {}).get("after"),
        "ok": (result or {}).get("ok"),
        "source": "m49337_daily_review_auto",
    }
    try:
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49337_daily_review_auto.log", level="debug")


def self_check(date_str: str | None = None) -> int:
    _date = date_str or time.strftime("%Y%m%d")
    _p = review_path(_date)
    _rows = _load_review(_p)
    _pending = [r for r in _rows if r.get("review_state") == "pending"]
    _ok = len(_rows) >= 10 and len(_pending) >= 10
    print(json.dumps({
        "date": _date, "path": _p, "rows": len(_rows),
        "pending": len(_pending), "ok": _ok,
    }, ensure_ascii=False, indent=2))
    return 0 if _ok else 1


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.37 刀1：每日复核生成·独立调度入口")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当天")
    _ap.add_argument("--min", type=int, default=10)
    _ap.add_argument("--self-check", action="store_true",
                     help="只校验当天复核文件是否存在且 ≥10 条 pending")
    _ns = _ap.parse_args()
    if _ns.self_check:
        return self_check(_ns.date or None)
    _r = create_daily(_ns.date or None, _ns.min)
    _log(_r)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
