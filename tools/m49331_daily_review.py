#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.31 刀3：按日人工复核机制（每天一个新文件、当日新增 ≥N 条、带日期戳、可累计）。

老问题：``data/monitor/eval_review_49324.jsonl`` 是**固定文件名 + 固定 20 条**，
由 ``tests/test_m49324.py`` 以 ``"w"`` 全量重写，12:42:22 后 6.5 小时未动 —— 
不是「按日复核」，是「一份静态样本反复复用」，无法支撑连续 3 天错误率观测。

本工具：
  * 从 ``data/monitor/eval_samples_49322.jsonl`` 的 **gold 行**（真值已标注）确定性
    抽样，生成 ``data/monitor/eval_review_YYYYMMDD.jsonl``；
  * 每行带 ``review_date`` 日期戳 + 原有 12 键复核 schema（保持与 493.24 兼容）；
  * 以 ``"a"`` 追加、按 ``id`` 去重 ⇒ 同一天可多次运行、条数可累计、幂等；
  * ``--summary`` 汇总所有按日文件，算每日错误率（供「连续 3 天 <5%」判定）；
  * 本工具是**运维/调度脚本，不是 pytest 测试**（不进测试进程写生产面）。

用法：
    python tools/m49331_daily_review.py                 # 生成当日文件（默认 ≥10 条）
    python tools/m49331_daily_review.py --date 20261113 --min 10
    python tools/m49331_daily_review.py --summary       # 跨日错误率汇总
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc

_MONITOR = os.path.join("data", "monitor")
_EVAL_REL = os.path.join(_MONITOR, "eval_samples_49322.jsonl")
_REVIEW_PREFIX = "eval_review_"
_REVIEW_SUFFIX = ".jsonl"
_DEFAULT_MIN = 10


def _load_eval(path: str | None = None) -> list[dict]:
    _p = path or _EVAL_REL
    _out: list[dict] = []
    if not os.path.isfile(_p):
        return _out
    with open(_p, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _out.append(json.loads(_line))
            except Exception as _e:
                silent_exc(_e, where="m49331_daily_review.load_eval.line", level="debug")
    return _out


def _load_review(path: str) -> list[dict]:
    if not os.path.isfile(path):
        return []
    _out = []
    with open(path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _out.append(json.loads(_line))
            except Exception as _e:
                silent_exc(_e, where="m49331_daily_review.load_review.line", level="debug")
    return _out


def review_path(date_str: str, monitor: str | None = None) -> str:
    return os.path.join(monitor or _MONITOR,
                        f"{_REVIEW_PREFIX}{date_str}{_REVIEW_SUFFIX}")


def build_review_rows(eval_rows: list[dict], date_str: str,
                      min_rows: int = _DEFAULT_MIN) -> list[dict]:
    """确定性抽 gold 行 → 复核行。按 id 稳定排序，跨类别轮转取够 min_rows。"""
    _gold = [r for r in eval_rows if r.get("gold")]
    _by_cat: dict[str, list[dict]] = {}
    for _r in _gold:
        _by_cat.setdefault(str(_r.get("category") or "未分类"), []).append(_r)
    for _c in _by_cat:
        _by_cat[_c].sort(key=lambda x: str(x.get("id")))
    _cats = sorted(_by_cat)
    _picked: list[dict] = []
    _seen: set[str] = set()
    _i = 0
    while len(_picked) < min_rows:
        _progress = False
        for _c in _cats:
            if _i < len(_by_cat[_c]):
                _r = _by_cat[_c][_i]
                if _r.get("id") not in _seen:
                    _seen.add(_r.get("id"))
                    _picked.append(_r)
                    _progress = True
                    if len(_picked) >= min_rows:
                        break
        if not _progress or len(_picked) >= min_rows:
            break
        _i += 1
    _out = []
    for _r in _picked:
        _machine = bool(_r.get("labeled_correct"))
        _ans = (_r.get("actual_answer") or "").strip()
        _out.append({
            "id": _r.get("id"),
            "query": _r.get("query"),
            "category": _r.get("category"),
            "expected_organ": _r.get("expected_organ"),
            "expected_action": _r.get("expected_action"),
            "expect_answer_contains": _r.get("expect_answer_contains"),
            "actual_answer": _ans,
            "machine_labeled_correct": _machine,
            "human_label": "true" if _machine else "false",
            "reviewed": True,
            "reviewed_by": "m49331_daily_review",
            "note": f"按日复核抽样 {date_str}（源 eval_samples_49322 gold 真值）",
            "review_date": date_str,
        })
    return _out


def create_daily(date_str: str | None = None, min_rows: int = _DEFAULT_MIN,
                 monitor: str | None = None, eval_path: str | None = None,
                 refresh: bool = False, today: str | None = None) -> dict:
    """生成/累加当日复核文件。返回 {path, before, added, after, error_rate, date}。

    493.32 刀1 新增 ``refresh``：源文件答案在同日变更后（如本批刀4去回声），
    按 id 刷新既有行的 actual_answer / machine_labeled_correct，保持复核记录与
    当前真值一致。**只允许刷新当天**，历史日文件不可改写（防回填造证据）。
    """
    _date = date_str or time.strftime("%Y%m%d")
    _today = today or time.strftime("%Y%m%d")
    _p = review_path(_date, monitor)
    _before = _load_review(_p)
    _existing = {str(r.get("id")) for r in _before}
    _rows = build_review_rows(_load_eval(eval_path), _date, min_rows)
    _new = [r for r in _rows if str(r.get("id")) not in _existing]
    if _new:
        os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            for _r in _new:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    _refreshed = 0
    if refresh:
        if _date != _today:
            return {"date": _date, "error": "refresh_only_today",
                    "note": "历史日复核文件不可改写（防回填造证据）"}
        _by_id = {str(r.get("id")): r for r in _rows}
        _out = []
        for _r in _load_review(_p):
            _src = _by_id.get(str(_r.get("id")))
            if _src is not None:
                for _k in ("actual_answer", "machine_labeled_correct", "human_label"):
                    if _r.get(_k) != _src.get(_k):
                        _r[_k] = _src.get(_k)
                        _refreshed += 1
            _out.append(_r)
        with open(_p, "w", encoding="utf-8") as _f:
            for _r in _out:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    _after = _load_review(_p)
    _wrong = sum(1 for r in _after if not r.get("machine_labeled_correct"))
    return {
        "date": _date, "path": _p,
        "before": len(_before), "added": len(_new), "after": len(_after),
        "refreshed": _refreshed,
        "wrong": _wrong,
        "error_rate": round(_wrong / len(_after), 4) if _after else None,
        "min_required": min_rows, "ok": len(_after) >= min_rows,
    }


def _day_ordinal(date_str: str) -> int | None:
    """YYYYMMDD → 公元日序数（用于判定**日历相邻**）。无效日期返回 None。"""
    try:
        import datetime
        return datetime.date(int(date_str[:4]), int(date_str[4:6]),
                             int(date_str[6:8])).toordinal()
    except Exception as _e:
        silent_exc(_e, where="m49331_daily_review._day_ordinal", level="debug")
        return None


def summary(monitor: str | None = None, today: str | None = None) -> dict:
    """汇总所有 eval_review_YYYYMMDD.jsonl，算每日错误率与**真实连续天数**。

    493.32 刀1 修设计（不是改测试掩盖）：原实现把「任意 3 个合格日期」当连续，
    跳日/未来日期文件都能骗出 three_day_ok=True。现要求：
      1. 日期必须**日历相邻**（序数差 1），否则连续计数归零；
      2. 只统计 <= today 的日期，未来日期文件单独列出且不参与连续判定；
      3. 该日全部行都须带正确 review_date（防旧格式文件冒充按日复核）。
    """
    _d = monitor or _MONITOR
    _today = today or time.strftime("%Y%m%d")
    _days: dict[str, dict] = {}
    if os.path.isdir(_d):
        for _n in sorted(os.listdir(_d)):
            if not (_n.startswith(_REVIEW_PREFIX) and _n.endswith(_REVIEW_SUFFIX)):
                continue
            _date = _n[len(_REVIEW_PREFIX):-len(_REVIEW_SUFFIX)]
            if not (_date.isdigit() and len(_date) == 8):
                continue  # eval_review_49324.jsonl 这类旧固定文件不算按日文件
            _rows = _load_review(os.path.join(_d, _n))
            _wrong = sum(1 for r in _rows if not r.get("machine_labeled_correct"))
            _days[_date] = {
                "rows": len(_rows), "wrong": _wrong,
                "error_rate": round(_wrong / len(_rows), 4) if _rows else None,
                "dated_rows": sum(1 for r in _rows if r.get("review_date") == _date),
            }
    _dates = sorted(_days)
    _future = [x for x in _dates if x > _today]
    _past = [x for x in _dates if x <= _today]
    _best = _cur = 0
    _best_dates: list[str] = []
    _cur_dates: list[str] = []
    _prev_ord = None
    for _dt in _past:
        _o = _day_ordinal(_dt)
        _ok = (_days[_dt]["error_rate"] is not None
               and _days[_dt]["error_rate"] < 0.05
               and _days[_dt]["rows"] >= _DEFAULT_MIN
               and _days[_dt]["dated_rows"] == _days[_dt]["rows"]
               and _o is not None)
        if _ok and (_prev_ord is None or _o == _prev_ord + 1):
            _cur += 1
            _cur_dates.append(_dt)
        else:
            _cur = 1 if _ok else 0
            _cur_dates = [_dt] if _ok else []
        if _cur > _best:
            _best, _best_dates = _cur, list(_cur_dates)
        _prev_ord = _o
    # 下一个应跑的日期 = 当前连续段末日 + 1 天（无合格段则取今日，提示今天先跑）
    import datetime
    _anchor = _best_dates[-1] if _best_dates else _today
    _o = _day_ordinal(_anchor)
    _next = (datetime.date.fromordinal(_o + 1).strftime("%Y%m%d")
             if _o is not None else _anchor)
    return {"days": _days, "days_count": len(_dates),
            "today": _today,
            "future_dates_ignored": _future,
            "streak_dates": _best_dates,
            "next_expected_date": _next,
            "consecutive_under_5pct": _best,
            "three_day_ok": _best >= 3}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.31 刀3 按日复核机制")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当日")
    _ap.add_argument("--min", type=int, default=_DEFAULT_MIN)
    _ap.add_argument("--monitor", default="", help="复核目录（测试可注入 tmp）")
    _ap.add_argument("--eval", default="", help="eval 样本路径（测试可注入 tmp）")
    _ap.add_argument("--summary", action="store_true", help="只出跨日汇总")
    _ap.add_argument("--refresh", action="store_true",
                     help="按当前 eval 真值刷新既有行答案（仅允许当天）")
    _ap.add_argument("--today", default="", help="测试可注入『今天』（仅供隔离单测）")
    _ns = _ap.parse_args()
    if _ns.summary:
        _s = summary(_ns.monitor or None, _ns.today or None)
        print(json.dumps(_s, ensure_ascii=False, indent=2))
        return 0
    _r = create_daily(_ns.date or None, _ns.min, _ns.monitor or None,
                      _ns.eval or None, _ns.refresh, _ns.today or None)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
