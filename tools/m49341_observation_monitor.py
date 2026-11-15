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
    """★493.44/493.45：fastpath 质量（four-way：none/code_path/graceful/substantive）。"""
    try:
        from tools.m49345_fourway import fourway
        _r = fourway()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.fourway", level="warning")
        return {}
    _n = _r.get("total") or 1
    return {"total": _r.get("total"),
            "none_rate": round(_r.get("none", 0) / _n * 100, 1),
            "code_path_rate": round(_r.get("code_path", 0) / _n * 100, 1),
            "ok_rate": round((_r.get("graceful", 0) + _r.get("substantive", 0)) / _n * 100, 1),
            "graceful": _r.get("graceful", 0),
            "substantive": _r.get("substantive", 0),
            "substantive_rate": _r.get("substantive_rate", 0.0),
            "top_actions": []}


def _m49346_action_audit():
    """★493.46 刀2：动作审计统计（执行次数/成功率/最近动作；读 action_audit.jsonl）。"""
    try:
        import config as _c
        if not bool(getattr(_c, "M49346_ACTION_AUDIT_REPORT_FLAG", True)):
            return {}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.audit.flag", level="debug")
    _p = os.path.join(_ROOT, "data", "monitor", "action_audit.jsonl")
    if not os.path.isfile(_p):
        return {"total": 0, "ok": 0, "fail": 0, "success_rate": 0.0, "recent": []}
    _rows = []
    try:
        with open(_p, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _rows.append(json.loads(_line))
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49341_monitor.audit.parse", level="debug")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.audit.read", level="warning")
        return {}
    try:
        from nucleus.proc_gen import proc_gen_str
        _pg = proc_gen_str()
        _cur = [r for r in _rows if not r.get("proc_gen") or r.get("proc_gen") == _pg]
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.audit.pg", level="debug")
        _cur = _rows
    _total = len(_cur)
    _ok = sum(1 for r in _cur if r.get("ok"))
    _recent = [{"ts": r.get("ts"), "action_id": r.get("action_id"),
                "ok": r.get("ok"), "organ": r.get("organ")}
               for r in _cur[-5:]]
    return {"total": _total, "ok": _ok, "fail": _total - _ok,
            "success_rate": round(_ok / _total * 100, 1) if _total else 0.0,
            "recent": _recent}


def render_md(r, warnings, seven, l3, peak, qual=None, audit=None):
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
            "## 6. fastpath 质量（493.44/493.45 four-way）",
            f"- 总条数：{qual.get('total')}",
            f"- **None 率：{qual.get('none_rate')}%**（目标 <20%）",
            f"- **问题代码路径率：{qual.get('code_path_rate')}%**（目标 <10%）",
            f"- **graceful（礼貌拒答）：{qual.get('graceful')} 条**",
            f"- **substantive（实质回答）：{qual.get('substantive')} 条 → 实质率 {qual.get('substantive_rate')}%**（目标 >30%）",
            "",
        ]
    if audit:
        _lines += [
            "## 7. 动作审计（493.46）",
            f"- 执行次数：{audit.get('total')}（成功 {audit.get('ok')} / 失败 {audit.get('fail')}）",
            f"- **成功率：{audit.get('success_rate')}%**",
            f"- 最近动作：{audit.get('recent')}",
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
    try:
        _audit = _m49346_action_audit()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.action_audit", level="warning")
        _audit = {}
    _md = render_md(_r, _w, _seven, _l3, _peak, _qual, _audit)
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
