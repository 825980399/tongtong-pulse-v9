#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.41 刀1：盲评/7天观测监控（四件套补齐）。

在 493.40（m49340_observation_monitor）基础上补齐四项：
  1. **seven_day_ok**：`m49331.summary()` 连续 7 天达标判定，窗口从 D4（20261118）起，不复用 D1-D3；
  2. **L3 指标**：日报加 L3 queue_depth / rejected / limit（L2 放开后 L3 是下一堵点）；
  3. **当日峰值 queue_max_depth**：按日采样存档（`data/monitor/queue_peak_YYYYMMDD.json`），
     报告当日 L2/L3 峰值（采样频率越高越准）；
  4. **void 日显式跳过**：日报明确标注 1114 void（gold_pollution）不计入 streak，防人肉误读。

输出：`data/monitor/observation_7d_daily_report_YYYYMMDD.md`（与 493.40 同名覆盖，内容更全）
用法：`python tools/m49341_observation_monitor.py [--date 20261115]`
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
from tools.m49339_daily_monitor import build_report  # noqa: E402
from tools.m49331_daily_review import summary as _review_summary  # noqa: E402
from tools.m49340_observation_monitor import detect_warnings  # noqa: E402

_REPORT_DIR = os.path.join("data", "monitor")


def _read_layer_l3():
    """读 health_snapshot 的 backpressure.L3（queue_depth/rejected/limit/overflow）。"""
    try:
        _p = os.path.join(_ROOT, "data", "monitor", "health_snapshot.json")
        with open(_p, encoding="utf-8") as _f:
            _h = json.load(_f)
        _bp = (_h.get("backpressure") or {}).get("L3") or {}
        return {
            "l3_queue_depth": _bp.get("queue_depth"),
            "l3_limit": _bp.get("limit"),
            "l3_rejected": _bp.get("rejected"),
            "l3_overflow_allowed": _bp.get("overflow_allowed"),
        }
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.l3", level="warning")
        return {}


def _update_peak(date_str, l2_depth, l3_depth):
    """按日采样更新队列峰值存档，返回 (l2_peak, l3_peak, samples)。"""
    _p = os.path.join(_ROOT, "data", "monitor", f"queue_peak_{date_str}.json")
    _d = {"date": date_str, "l2_peak": 0, "l3_peak": 0, "samples": 0}
    try:
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8") as _f:
                _d.update(json.load(_f) or {})
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.peak.load", level="debug")
    _d["l2_peak"] = max(int(_d.get("l2_peak") or 0), int(l2_depth or 0))
    _d["l3_peak"] = max(int(_d.get("l3_peak") or 0), int(l3_depth or 0))
    _d["samples"] = int(_d.get("samples") or 0) + 1
    try:
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "w", encoding="utf-8") as _f:
            json.dump(_d, _f, ensure_ascii=False)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.peak.save", level="warning")
    return _d.get("l2_peak"), _d.get("l3_peak"), _d.get("samples")


def _m49344_fastpath_quality():
    """★493.44 刀5：fastpath 质量（None率 / 问题代码路径率 / 动作分布）。"""
    import re as _re
    from nucleus.self_index.fastpath import self_query_fastpath_explain
    _p = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
    if not os.path.isfile(_p):
        return {}
    _CODE = _re.compile(r"organs/|nucleus/|\.py\b|Pulse\w+\.py")
    _rows = [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]
    _ng = [r for r in _rows if not r.get("gold")]
    _n = len(_ng) or 1
    _none = _bad = 0
    _acts = {}
    for _r in _ng:
        _ex = self_query_fastpath_explain(str(_r.get("query") or ""))
        _a = _ex.get("answer")
        _cat = str(_r.get("category"))
        if not _a:
            _none += 1
        elif (_CODE.search(str(_a)) and "模块图" not in str(_a)
              and "条连接" not in str(_a)
              and _cat not in ("08_模块位置", "10_代码指称")):
            _bad += 1
        _aid = _ex.get("action_id") or "none"
        _acts[_aid] = _acts.get(_aid, 0) + 1
    return {"total": len(_ng), "none_rate": round(_none / _n * 100, 1),
            "code_path_rate": round(_bad / _n * 100, 1),
            "ok_rate": round((len(_ng) - _none - _bad) / _n * 100, 1),
            "top_actions": sorted(_acts.items(), key=lambda x: -x[1])[:6]}


def render_md(r, warnings, seven, l3, peak, qual=None):
    _h = r.get("health") or {}
    _ab = r.get("ab") or {}
    _flag = "⚠️ 有预警" if warnings else "✅ 无预警"
    _l2_peak, _l3_peak, _samples = peak
    _days = (seven or {}).get("days") or {}
    _void_days = [d for d, v in _days.items() if v.get("void")]
    if _void_days:
        _parts = [f"{_d} void（{_days[_d].get('invalid_reason') or 'unknown'}）"
                  for _d in _void_days]
        _void_note = "、".join(_parts) + "，不计入 streak"
    else:
        _void_note = "本窗口无 void 日"

    _lines = [
        f"# 7天观测日报 · {r['date']} · {_flag}",
        "",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- proc_gen：`{_h.get('proc_gen')}`（重启换代次，不算断链）",
        "",
        f"- **void 日跳过**：{_void_note}",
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
        f"- 连续达标天数：{r['consecutive']}（three_day_ok={r['three_day_ok']}，"
        f"seven_day_ok={seven.get('seven_day_ok')}，窗口起 {seven.get('seven_day_window_start')}）",
        f"- streak：{r['streak']}",
        "",
        "## 3. L2 背压 / 当日峰值",
        f"- L2 rejected：{_h.get('l2_rejected')} / overflow：{_h.get('l2_overflow_allowed')}",
        f"- L2 当前深度：{_h.get('l2_queue_depth')}（limit {_h.get('l2_limit')}）",
        f"- **L2 当日峰值 queue_max_depth：{_l2_peak}**（采样 {_samples} 次）",
        f"- published：{_h.get('published')} / emitted：{_h.get('emitted')}",
        "",
        "## 4. L3 背压（下一堵点）",
        f"- L3 当前深度：{l3.get('l3_queue_depth')}（limit {l3.get('l3_limit')}）",
        f"- L3 rejected：{l3.get('l3_rejected')} / overflow：{l3.get('l3_overflow_allowed')}",
        f"- **L3 当日峰值 queue_max_depth：{_l3_peak}**（采样 {_samples} 次）",
        "",
        "## 5. A/B winner 分布",
        f"- total={_ab.get('total')} legacy={_ab.get('legacy')} real={_ab.get('real')}",
        f"- dual_channel_rows={_ab.get('dual_channel_rows')}",
        f"- real_winners={_ab.get('real_winners')}",
        "",
    ]
    if qual:
        _lines += [
            "## 6. fastpath 质量（493.44）",
            f"- 总条数：{qual.get('total')}",
            f"- **None 率：{qual.get('none_rate')}%**（目标 <40%）",
            f"- **问题代码路径率：{qual.get('code_path_rate')}%**（目标 <10%）",
            f"- 正常答案率：{qual.get('ok_rate')}%（目标 >45%）",
            f"- 动作分布 Top：{qual.get('top_actions')}",
            "",
        ]
    return "\n".join(_lines)


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.41 刀1 监控四件套")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当天")
    _ns = _ap.parse_args()
    _date = _ns.date or time.strftime("%Y%m%d")
    try:
        _r = build_report(_date)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.build_report", level="warning")
        _r = {"date": _date, "rows": 0, "pending": 0, "ids": [],
              "review_path": "", "human_error_rate": None,
              "human_reviewed_rows": 0, "streak": [], "consecutive": 0,
              "three_day_ok": False, "health": {}, "ab": {}}
    try:
        _seven = _review_summary()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.summary", level="warning")
        _seven = {}
    _l3 = _read_layer_l3()
    _peak = _update_peak(_date, (_r.get("health") or {}).get("l2_queue_depth"),
                         _l3.get("l3_queue_depth"))
    _w = detect_warnings(_r)
    # 四件套附加预警：L3 逼近上限
    _limit3 = _l3.get("l3_limit") or 0
    _depth3 = _l3.get("l3_queue_depth") or 0
    if _limit3 and _depth3 >= max(1, int(_limit3 * 0.8)):
        _w.append(f"L3 队列深度 {_depth3} 逼近上限 {_limit3}（>=80%）")
    try:
        _qual = _m49344_fastpath_quality()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.fastpath_quality", level="warning")
        _qual = {}
    _md = render_md(_r, _w, _seven, _l3, _peak, _qual)
    _out = os.path.join(_ROOT, _REPORT_DIR, f"observation_7d_daily_report_{_date}.md")
    os.makedirs(os.path.dirname(_out), exist_ok=True)
    with open(_out, "w", encoding="utf-8") as _f:
        _f.write(_md)
    # 终端可能是 GBK：打印时把 emoji 降级为文本（文件仍以 utf-8 完整写入）。
    print(_md.replace("⚠️", "[WARN]").replace("✅", "[OK]"))
    print(f"\n[m49341] 已写 {_out}（预警 {len(_w)} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
