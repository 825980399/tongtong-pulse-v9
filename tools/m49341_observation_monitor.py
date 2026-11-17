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
    # ★493.50 刀3：按 action 聚合（验收：≥10 个 action_id 有成功记录）。
    #   区分 drill（演练注入）与真实成功，不把演练冒充生产。
    _by_action: dict[str, dict] = {}
    for r in _cur:
        _aid = str(r.get("action_id") or "")
        if not _aid:
            continue
        _d = _by_action.setdefault(_aid, {"total": 0, "ok": 0, "drill_ok": 0})
        _d["total"] += 1
        if r.get("ok"):
            _d["ok"] += 1
            if r.get("drill"):
                _d["drill_ok"] += 1
    return {"total": _total, "ok": _ok, "fail": _total - _ok,
            "success_rate": round(_ok / _total * 100, 1) if _total else 0.0,
            "recent": _recent, "by_action": _by_action,
            "distinct_actions": len(_by_action),
            "distinct_ok_actions": sum(1 for v in _by_action.values() if v["ok"] > 0)}


def _m49349_gray_metrics():
    """★493.49 刀5：fastpath 灰度期 5 项指标 + 回滚判定（落日报，供生产观测）。

    指标与回滚阈值（任务书刀5）：
      1. 灰度命中率 = `answer_source=local_gray` 占影子行比例 —— 与 pct 偏差 >2 倍；
      2. 本地答案错误率 = 盲评 gray 样本单列（partial 按 0.5 错，与刀1 同口径）—— >5%；
      3. 降级率（graceful）= fourway —— >15%；
      4. 延迟 p95 = 影子行 elapsed_ms —— 比对照高 20%（本批无对照基线，只记录）；
      5. 崩溃/异常 = 影子行 error_reason/无答案计数 —— 任一非零新增。
    回滚动作：`M49345_FASTPATH_GRAY_PERCENT=0`（本函数标 rolled_back 并给出原因）。
    """
    import glob

    import config as _c
    try:
        _pct = int(getattr(_c, "M49345_FASTPATH_GRAY_PERCENT", 0) or 0)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49349_gray.pct", level="debug")
        _pct = 0

    _shadow = os.path.join(_ROOT, "data", "monitor", "self_query_shadow.jsonl")
    _rows: list[dict] = []
    if os.path.isfile(_shadow):
        try:
            with open(_shadow, encoding="utf-8") as _f:
                for _line in _f:
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _rows.append(json.loads(_line))
                    except Exception as _e:  # noqa: BLE001
                        silent_exc(_e, where="m49349_gray.shadow.parse", level="debug")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49349_gray.shadow.read", level="warning")

    _gray = [r for r in _rows if str(r.get("answer_source") or "") == "local_gray"]
    _n = len(_rows) or 1
    _gray_rate = round(len(_gray) / _n * 100, 2) if _rows else None

    # 2) 本地答案错误率：盲评复核文件里 answer_source=local_gray 的已回填行
    _gray_rev: list[dict] = []
    for _p in glob.glob(os.path.join(_ROOT, "data", "monitor", "eval_review_*.jsonl")):
        try:
            with open(_p, encoding="utf-8") as _f:
                for _line in _f:
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _r = json.loads(_line)
                    except Exception as _e:  # noqa: BLE001
                        silent_exc(_e, where="m49349_gray.review.parse", level="debug")
                        continue
                    if (str(_r.get("answer_source") or "") == "local_gray"
                            and str(_r.get("human_label") or "").strip()
                            in ("true", "false", "partial")):
                        _gray_rev.append(_r)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49349_gray.review.read", level="debug")
    _gr_false = sum(1 for r in _gray_rev
                    if str(r.get("human_label")).strip() == "false")
    _gr_partial = sum(1 for r in _gray_rev
                      if str(r.get("human_label")).strip() == "partial")
    _gray_err = (round((_gr_false + 0.5 * _gr_partial) / len(_gray_rev), 4)
                 if _gray_rev else None)

    # 3) 降级率（graceful）：fourway 全量
    _grace_rate = None
    try:
        from tools.m49345_fourway import fourway
        _fw = fourway()
        _den = max(1, _fw["total"] - _fw.get("out_of_scope", 0))
        _grace_rate = round(_fw.get("graceful", 0) / _den * 100, 1)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49349_gray.fourway", level="warning")

    # 4) 延迟 p95（影子行 elapsed_ms）
    _lat = sorted(int(r.get("elapsed_ms")) for r in _rows
                  if r.get("elapsed_ms") is not None)
    _p95 = _lat[min(len(_lat) - 1, int(len(_lat) * 0.95))] if _lat else None

    # 5) 崩溃/异常：只统计**灰度行**（local_gray）的 error_reason/无答案。
    #    灰度未上线（gray_rows=0）记 0 —— 拿历史影子行（本就大量 no_match）算会误报回滚。
    _err_rows = sum(
        1 for r in _gray
        if r.get("error_reason")
        or (r.get("would_answer") is None and not r.get("skipped_by_guard")))
    _err_rate = round(_err_rows / len(_gray) * 100, 2) if _gray else None
    # 参考：全量影子行异常率（不参与回滚判定）
    _shadow_err_rows = sum(
        1 for r in _rows
        if r.get("error_reason")
        or (r.get("would_answer") is None and not r.get("skipped_by_guard")))

    _reasons: list[str] = []
    if _pct > 0 and _gray_rate is not None and _gray_rate > max(2.0, _pct * 2):
        _reasons.append(f"灰度命中率 {_gray_rate}% 超 2×pct({_pct}%)")
    if _gray_err is not None and _gray_err > 0.05:
        _reasons.append(f"gray 盲评错误率 {_gray_err:.1%} >5%")
    if _grace_rate is not None and _grace_rate > 15:
        _reasons.append(f"graceful 降级率 {_grace_rate}% >15%")
    if _err_rows > 0:
        _reasons.append(f"灰度行异常 {_err_rows} 条（error_reason/无答案，任一非零新增）")

    # ★493.53 刀4：样本门槛二选一——gray 已盲评 ≥10 或 shadow 全量 ≥30
    #   （1% 灰度下每日 gray 太稀，shadow 全量做反事实质量样本）
    _sample_gate = ("gray>=10" if len(_gray_rev) >= 10
                    else ("shadow>=30" if len(_rows) >= 30 else "insufficient"))
    return {"gray_percent": _pct, "shadow_rows": len(_rows),
            "gray_rows": len(_gray), "gray_hit_rate": _gray_rate,
            "gray_review_rows": len(_gray_rev), "gray_error_rate": _gray_err,
            "graceful_rate": _grace_rate, "latency_p95_ms": _p95,
            "gray_error_rows": _err_rows, "error_rate": _err_rate,
            "shadow_error_rows": _shadow_err_rows,
            "sample_gate": _sample_gate,
            "rollback_reasons": _reasons, "rolled_back": bool(_reasons)}


def render_md(r, warnings, seven, l3, peak, qual=None, audit=None, gray=None):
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
            f"- **按 action 聚合：{audit.get('distinct_actions')} 个 action_id，"
            f"其中 {audit.get('distinct_ok_actions')} 个有成功记录**（493.50 刀3）",
            f"- 最近动作：{audit.get('recent')}",
            "",
        ]
    if gray:
        _rb = gray.get("rollback_reasons") or []
        _lines += [
            "## 8. fastpath 灰度监控（493.49）",
            f"- 灰度比例：`M49345_FASTPATH_GRAY_PERCENT={gray.get('gray_percent')}`",
            f"- **灰度命中率：{gray.get('gray_hit_rate')}%**"
            f"（{gray.get('gray_rows')}/{gray.get('shadow_rows')} 影子行；"
            f"与 pct 偏差 >2 倍 → 回滚）",
            f"- **本地答案错误率（gray 盲评单列）：{gray.get('gray_error_rate')}**"
            f"（{gray.get('gray_review_rows')} 条已盲评；>5% → 回滚）",
            f"- **降级率（graceful）：{gray.get('graceful_rate')}%**（>15% → 回滚）",
            f"- 延迟 p95：{gray.get('latency_p95_ms')} ms（比对照高 20% → 回滚；"
            f"本批无对照基线，仅记录）",
            f"- 崩溃/异常：{gray.get('gray_error_rows')} 条灰度行"
            f"（error_reason/无答案；全量影子异常参考 {gray.get('shadow_error_rows')} 条；"
            f"`pulse_errors` 未落 health_snapshot，以灰度行为代理）",
            f"- **回滚判定：{'⚠️ 需回滚' if gray.get('rolled_back') else '✅ 正常'}**"
            + (f"（{'；'.join(_rb)}）" if _rb else ""),
            "- 回滚动作：`M49345_FASTPATH_GRAY_PERCENT=0` 并标 `rolled_back`",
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
    try:
        _gray = _m49349_gray_metrics()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49341_monitor.gray", level="warning")
        _gray = {}
    _md = render_md(_r, _w, _seven, _l3, _peak, _qual, _audit, _gray)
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
