#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.39 刀1：盲评每日监控日报（D1-D3 期间每天自动收集指标）。

指标（任务书刀1）：
  1. 当日复核条数与 id 集合（``eval_review_YYYYMMDD.jsonl``）；
  2. 人工错误率（``m49331.summary()`` 的 human_error_rate）；
  3. L2 rejected / overflow_allowed / 队列深度（``health_snapshot.json`` backpressure.L2）；
  4. proc_gen（重启分段，换代次不算断链）；
  5. A/B winner 分布（``m49334.summarize_ab``，自动排除 legacy）。

输出：``data/monitor/blind_review_daily_report_YYYYMMDD.md``
用法：``python tools/m49339_daily_monitor.py [--date 20261115]``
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
from tools.m49331_daily_review import review_path, _load_review, summary  # noqa: E402

_HEALTH = os.path.join("data", "monitor", "health_snapshot.json")
_COMPARE = os.path.join("data", "monitor", "shadow_rule_compare.jsonl")
_REPORT_DIR = os.path.join("data", "monitor")


def _read_health():
    """读活体自建 health_snapshot.json 的 L2 背压 / proc_gen / 流量指标。"""
    try:
        with open(os.path.join(_ROOT, _HEALTH), encoding="utf-8") as _f:
            _h = json.load(_f)
        _bp = (_h.get("backpressure") or {}).get("L2") or {}
        return {
            "proc_gen": _h.get("proc_gen"),
            "l2_rejected": _bp.get("rejected"),
            "l2_overflow_allowed": _bp.get("overflow_allowed"),
            "l2_queue_depth": _bp.get("queue_depth"),
            "l2_limit": _bp.get("limit"),
            "published": (_h.get("info_field") or {}).get("published"),
            "emitted": (_h.get("pulse") or {}).get("emitted"),
        }
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49339_monitor.health", level="warning")
        return {}


def _read_ab():
    try:
        from tools.m49334_ab_upgrade import summarize_ab
        return summarize_ab(os.path.join(_ROOT, _COMPARE))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49339_monitor.ab", level="warning")
        return {}


def build_report(date_str: str) -> dict:
    _p = review_path(date_str)
    _rows = _load_review(_p)
    _ids = [str(r.get("id")) for r in _rows]
    _pending = sum(1 for r in _rows if r.get("review_state") == "pending")
    _s = summary()
    _day = (_s.get("days") or {}).get(date_str) or {}
    return {
        "date": date_str,
        "review_path": _p,
        "rows": len(_rows),
        "pending": _pending,
        "ids": _ids,
        "human_error_rate": _day.get("human_error_rate"),
        "human_reviewed_rows": _day.get("human_reviewed_rows"),
        "streak": _s.get("streak_dates"),
        "consecutive": _s.get("consecutive_under_5pct"),
        "three_day_ok": _s.get("three_day_ok"),
        "health": _read_health(),
        "ab": _read_ab(),
    }


def render_md(r: dict) -> str:
    _h = r.get("health") or {}
    _ab = r.get("ab") or {}
    _lines = [
        f"# 盲评日报 · {r['date']}",
        "",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- proc_gen：`{_h.get('proc_gen')}`（重启换代次，不算断链）",
        "",
        "## 1. 当日复核",
        f"- 文件：`{r['review_path']}`",
        f"- 条数：{r['rows']}（pending {r['pending']}）",
        f"- id 集合：{', '.join(r['ids']) or '（空）'}",
        "",
        "## 2. 人工错误率",
        f"- human_error_rate：{r['human_error_rate']}（已人工复核 {r['human_reviewed_rows']} 条）",
        f"- 连续达标天数：{r['consecutive']}（three_day_ok={r['three_day_ok']}）",
        f"- streak：{r['streak']}",
        "",
        "## 3. L2 背压",
        f"- rejected：{_h.get('l2_rejected')}",
        f"- overflow_allowed：{_h.get('l2_overflow_allowed')}",
        f"- 队列深度：{_h.get('l2_queue_depth')}（limit {_h.get('l2_limit')}）",
        f"- published：{_h.get('published')} / emitted：{_h.get('emitted')}",
        "",
        "## 4. A/B winner 分布",
        f"- total={_ab.get('total')} legacy={_ab.get('legacy')} real={_ab.get('real')}",
        f"- dual_channel_rows={_ab.get('dual_channel_rows')}",
        f"- real_winners={_ab.get('real_winners')}",
        "",
    ]
    return "\n".join(_lines)


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.39 刀1 盲评每日监控日报")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当天")
    _ns = _ap.parse_args()
    _date = _ns.date or time.strftime("%Y%m%d")
    _r = build_report(_date)
    _md = render_md(_r)
    _out = os.path.join(_ROOT, _REPORT_DIR, f"blind_review_daily_report_{_date}.md")
    os.makedirs(os.path.dirname(_out), exist_ok=True)
    with open(_out, "w", encoding="utf-8") as _f:
        _f.write(_md)
    print(_md)
    print(f"\n[daily-monitor] 已写 {_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
