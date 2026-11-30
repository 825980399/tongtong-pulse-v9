#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.40 刀1：7天观测（D4-D10）每日监控 + 断链预警。

在 493.39 盲评日报（``m49339_daily_monitor.build_report``）基础上扩展：
  1. 当日人工错误率 / 连续达标天数（streak）；
  2. L2 rejected / overflow / 峰值深度；
  3. proc_gen（重启分段，不算断链）；
  4. A/B winner 分布；
  5. **断链预警信号检测**（缺文件/条数不足/未连续/L2 逼近上限/rejected 冒头/AB 空）。
出现任一预警 → 日报标 ⚠️。

输出：``data/monitor/observation_7d_daily_report_YYYYMMDD.md``
用法：``python tools/m49340_observation_monitor.py [--date 20261115]``
"""
import argparse
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from tools.m49339_daily_monitor import build_report  # noqa: E402

_REPORT_DIR = os.path.join("data", "monitor")


def detect_warnings(r: dict) -> list:
    """断链预警信号检测。返回预警文案列表（空=健康）。只读，不影响任何链路。"""
    _w = []
    _h = r.get("health") or {}
    _ab = r.get("ab") or {}
    _limit = _h.get("l2_limit") or 0
    _depth = _h.get("l2_queue_depth") or 0
    _rej = _h.get("l2_rejected") or 0
    if not r.get("rows"):
        _w.append("复核文件缺失/为空（断链）")
    elif r.get("rows") < 10:
        _w.append(f"复核条数不足：{r.get('rows')} < 10")
    if (r.get("pending") or 0) < 10:
        _w.append(f"pending 不足：{r.get('pending')} < 10")
    if (r.get("consecutive") or 0) == 0:
        _w.append("连续达标天数 = 0（未形成连续窗口）")
    if _limit and _depth >= max(1, int(_limit * 0.8)):
        _w.append(f"L2 队列深度 {_depth} 逼近上限 {_limit}（>=80%）")
    if _rej:
        _w.append(f"L2 rejected = {_rej}（>0，需关注）")
    if not _ab or (_ab.get("real") or 0) == 0:
        _w.append("A/B 真实样本为空")
    return _w


def render_md(r: dict, warnings: list) -> str:
    _h = r.get("health") or {}
    _ab = r.get("ab") or {}
    _flag = "⚠️ 有预警" if warnings else "✅ 无预警"
    _lines = [
        f"# 7天观测日报 · {r['date']} · {_flag}",
        "",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- proc_gen：`{_h.get('proc_gen')}`（重启换代次，不算断链）",
        "",
    ]
    if warnings:
        _lines += ["## ⚠️ 断链预警信号", ""]
        for _w in warnings:
            _lines.append(f"- ⚠️ {_w}")
        _lines.append("")
    _lines += [
        "## 1. 当日复核",
        f"- 文件：`{r['review_path']}`",
        f"- 条数：{r['rows']}（pending {r['pending']}）",
        f"- id 集合：{', '.join(r['ids']) or '（空）'}",
        "",
        "## 2. 人工错误率 / 连续",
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
    _ap = argparse.ArgumentParser(description="493.40 刀1 7天观测监控+断链预警")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当天")
    _ns = _ap.parse_args()
    _date = _ns.date or time.strftime("%Y%m%d")
    try:
        _r = build_report(_date)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49340_observation.build_report", level="warning")
        _r = {"date": _date, "rows": 0, "pending": 0, "ids": [],
              "review_path": "", "human_error_rate": None,
              "human_reviewed_rows": 0, "streak": [], "consecutive": 0,
              "three_day_ok": False, "health": {}, "ab": {}}
    _w = detect_warnings(_r)
    _md = render_md(_r, _w)
    _out = os.path.join(_ROOT, _REPORT_DIR, f"observation_7d_daily_report_{_date}.md")
    os.makedirs(os.path.dirname(_out), exist_ok=True)
    with open(_out, "w", encoding="utf-8") as _f:
        _f.write(_md)
    # 终端可能是 GBK：打印时把 emoji 降级为文本（文件仍以 utf-8 完整写入）。
    print(_md.replace("⚠️", "[WARN]").replace("✅", "[OK]"))
    print(f"\n[observation-7d] 已写 {_out}（预警 {len(_w)} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
