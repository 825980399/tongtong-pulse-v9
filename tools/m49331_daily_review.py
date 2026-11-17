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


#: 493.33 刀1：独立复核渠道（任务书建议值）。**未**盲评前只是渠道占位 +
#: review_state=pending，绝不冒充已人工复核；抽样脚本不得填 human_label。
REVIEW_PENDING = "blind_review"
#: ★493.37 刀2：gold 里这两类是「问位置却答模块路径」的污染 gold（被误标 gold=True，
#:   如 01_器官位置 13 条、02_器官别名 7 条）。抽样（尤其 gold 对照组）时自动跳过，
#:   绝不进盲评分母。源行若已带 ``gold_polluted=true`` 亦跳过。
_GOLD_POLLUTED_CATEGORIES = ("01_器官位置", "02_器官别名")
#: 493.33 刀1：盲评工具写入的 reviewed_by 必须由此独立身份传入，禁用工具名。
FORBIDDEN_REVIEWER_TOKENS = ("m49331", "m49332", "m49333", "daily_review",
                             "script", "auto", "machine", "pending")

#: 合法的人工标签（对/错）；大小写与中英文兼容由盲评工具归一。
HUMAN_LABELS = ("true", "false", "partial")


def _rotation_index(date_str: str, n_groups: int) -> int:
    """由日历序数确定性派生当日抽样轮转下标（无随机、无状态、可重算）。"""
    _o = _day_ordinal(date_str)
    return (_o % n_groups) if (_o is not None and n_groups > 0) else 0


def build_review_rows(eval_rows: list[dict], date_str: str,
                      min_rows: int = _DEFAULT_MIN,
                      gold_control: int = 0) -> list[dict]:
    """确定性抽 **非 gold** 行 → **待盲评**复核行。

    ★493.33 刀1（复核独立化）：
      1. 旧实现固定取每个类别的 ``#0``，date_str 只进 note/review_date，
         故 20261113 与 20261114 的 10 个 id **完全相同** ⇒ 复核分母是假的。
         现按 ``(category, id)`` 稳定排序拍平全部 **非 gold** id，用日历序数派生
         ``rotation_index`` 切出当日连续 min_rows 个 id；相邻日期下标递增 ⇒
         id 集合必然不同且互不相交，3 天可完全不重样。
      2. 脚本**只抽样与留空**：``human_label=""``、``reviewed=False``、
         ``reviewed_by=REVIEW_PENDING``。旧实现把 machine_labeled_correct
         直接复制进 human_label 并自报工具名，是「假人工复核」的根源。
         真值由 ``tools/m49333_blind_review.py`` 经独立身份回填。
      3. ``machine_labeled_correct`` 保留作机器基线（供对照差异），但 summary
         的「已复核日」判据只看 human_label，不再拿机器标签冒充人工。
    ★493.34 刀1（抽样框修正）：抽样池从 **gold 改为 非 gold**。gold 行是「已确证可信」
      参考集，不应占复核主体；复核优先覆盖 **非 gold（生产候选）** 行，才能发现真问题。
      ``gold_control>0`` 时追加该数量 gold 行作对照（默认 0 ⇒ 全非 gold）。验收：
      min_rows>=5 时返回结果至少 5 条来自非 gold。
    """
    # ★493.34 刀1：抽样框 = 非 gold（生产候选）；gold 仅作可选对照。
    # ★493.37 刀2：gold 里 01/02 两类是「问位置却答模块路径」的污染 gold（误标 gold=True），
    #   抽样时自动跳过（源行 gold_polluted=true 亦跳过），绝不进盲评分母。
    _nongold = [r for r in eval_rows if not r.get("gold")]
    _gold = [r for r in eval_rows
             if r.get("gold")
             and not r.get("gold_polluted")
             and str(r.get("category") or "") not in _GOLD_POLLUTED_CATEGORIES]

    def _strat(pool: list[dict], n: int) -> tuple[list[dict], int]:
        _by_cat: dict[str, list[dict]] = {}
        for _r in pool:
            _by_cat.setdefault(str(_r.get("category") or "未分类"), []).append(_r)
        for _c in _by_cat:
            _by_cat[_c].sort(key=lambda x: str(x.get("id")))
        # 跨类别交错拍平（保证前 n 条覆盖多个类别，而非全挤在一个类别）
        _flat: list[dict] = []
        _max_len = max((len(v) for v in _by_cat.values()), default=0)
        for _i in range(_max_len):
            for _c in sorted(_by_cat):
                if _i < len(_by_cat[_c]):
                    _flat.append(_by_cat[_c][_i])
        _n_groups = max(1, len(_flat) // max(1, n))
        _k = _rotation_index(date_str, _n_groups)
        _start = _k * n
        return _flat[_start:_start + n], _k

    _picked, _k = _strat(_nongold, min_rows)
    if gold_control and _gold:
        _g, _ = _strat(_gold, gold_control)
        _picked += _g
    _out = []
    for _r in _picked:
        _machine = bool(_r.get("labeled_correct"))
        _ans = (_r.get("actual_answer") or "").strip()
        # ★493.49 刀2：固化「展示给盲评人的那条答案」的五分类 + 来源，供事后追溯。
        #   旧实现 fourway 是另起进程用 fastpath 重算，与盲评时展示的答案未必一致。
        try:
            from tools.m49345_fourway import classify as _classify_ans
            _ans_class = _classify_ans(_ans, _r.get("category"))
        except Exception as _e:
            silent_exc(_e, where="m49331_daily_review.answer_class", level="debug")
            _ans_class = None
        _out.append({
            "id": _r.get("id"),
            "query": _r.get("query"),
            "category": _r.get("category"),
            "gold": _r.get("gold"),          # ★493.34 刀1：把源行 gold 标记带进复核行，
                                             #   否则下游 `r.get("gold")` 恒为 None，
                                             #   「非 gold ≥5 条」验收会失真。
            "expected_organ": _r.get("expected_organ"),
            "expected_action": _r.get("expected_action"),
            "expect_answer_contains": _r.get("expect_answer_contains"),
            "actual_answer": _ans,
            "answer_class": _ans_class,       # ★493.49 刀2：none/code_path/…/out_of_scope
            "answer_source": (_r.get("answer_source") or "unknown"),  # ★493.49 刀2
            "machine_labeled_correct": _machine,
            "human_label": "",                 # ★留空，绝不自动填
            "reviewed": False,                 # ★未盲评即未复核
            "reviewed_by": REVIEW_PENDING,     # ★独立盲评渠道占位，非工具名
            "review_state": "pending",
            "review_source": "blind_review",
            "rotation_index": _k,
            "note": f"按日复核抽样 {date_str}（轮转组 {_k}）；待独立盲评回填",
            "review_date": date_str,
        })
    return _out


def create_daily(date_str: str | None = None, min_rows: int = _DEFAULT_MIN,
                 monitor: str | None = None, eval_path: str | None = None,
                 refresh: bool = False, today: str | None = None,
                 regenerate: bool = False) -> dict:
    """生成/累加当日复核文件。返回 {path, before, added, after, error_rate, date}。

    493.32 刀1 新增 ``refresh``：源文件答案在同日变更后（如本批刀4去回声），
    按 id 刷新既有行的 actual_answer / machine_labeled_correct，保持复核记录与
    当前真值一致。**只允许刷新当天**，历史日文件不可改写（防回填造证据）。
    """
    _date = date_str or time.strftime("%Y%m%d")
    _today = today or time.strftime("%Y%m%d")
    _p = review_path(_date, monitor)
    _before = _load_review(_p)
    # 493.33 刀1：按新轮转机制重建**当天**抽样（用于替换旧机制产出的固定 #0
    #   假复核行）。只允许当天；历史日不可改写；已由人工盲评回填的行必须保留，
    #   绝不丢人工产物。
    if regenerate:
        if _date != _today:
            return {"date": _date, "error": "regenerate_only_today",
                    "note": "历史日复核文件不可改写"}
        # 只保留**真正独立盲评**回填的行；旧机制产出的
        # human_label="true"(机器标签副本) + reviewed_by="m49331_daily_review"
        # 是假复核，必须丢弃，不能被当作人工产物继承。
        _keep = {}
        for _r in _before:
            _rv = str(_r.get("reviewed_by") or "")
            _hl = str(_r.get("human_label") or "").strip()
            if (_hl in HUMAN_LABELS and _rv and _rv != REVIEW_PENDING
                    and not any(_t in _rv.lower()
                                for _t in FORBIDDEN_REVIEWER_TOKENS)):
                _keep[str(_r.get("id"))] = _r
        _rows = build_review_rows(_load_eval(eval_path), _date, min_rows)
        _out = [_keep.get(str(r.get("id")), r) for r in _rows]
        os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
        with open(_p, "w", encoding="utf-8") as _f:
            for _r in _out:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
        _after = _load_review(_p)
        return {"date": _date, "path": _p, "before": len(_before),
                "added": len(_out), "after": len(_after),
                "kept_independent_reviews": len(_keep),
                "refreshed": 0, "wrong": sum(1 for r in _after
                                             if not r.get("machine_labeled_correct")),
                "error_rate": round(sum(1 for r in _after
                                        if not r.get("machine_labeled_correct")) / len(_after), 4)
                if _after else None,
                "min_required": min_rows, "ok": len(_after) >= min_rows,
                "regenerated": True}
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
                # ★493.33 刀1：只刷新机器侧真值；human_label / reviewed /
                #   reviewed_by 是**独立人工产物**，任何工具都不得覆写。
                for _k in ("actual_answer", "machine_labeled_correct"):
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
            # ★493.38 刀1：整文件 void（如 gold 污染作废的 1114）不计入连续天数，仅留档可追溯。
            _void = bool(_rows) and all(bool(r.get("void")) for r in _rows)
            # ★493.49 刀2/刀3：machine_labeled_correct=None 表示「未带机器标签」
            #   （如 493.49 统一抽样行），不能当成「机器判错」污染机器错误率。
            _machine_known = [r for r in _rows
                              if r.get("machine_labeled_correct") is not None]
            _wrong = sum(1 for r in _machine_known
                         if r.get("machine_labeled_correct") is False)
            # ★493.33 刀1：独立复核态统计。machine_error_rate 只是机器基线，
            #   真正能进「连续 N 天」分母的必须是**人工盲评回填**的行。
            _human = [r for r in _rows if str(r.get("human_label") or "").strip()
                      in HUMAN_LABELS]
            _human_wrong = sum(1 for r in _human
                               if str(r.get("human_label")).strip() == "false")
            # ★493.49 刀1：partial 按 0.5 错计入分子（与 m49333.apply_labels 同口径）。
            #   旧实现 partial 只进分母不进分子 ⇒ 全填「部分」时错误率 0%，可骗过
            #   「连续 3 天 <5%」门槛，是无意识软造假漏洞。
            _human_partial = sum(1 for r in _human
                                 if str(r.get("human_label")).strip() == "partial")
            _human_err_num = _human_wrong + 0.5 * _human_partial
            _reviewers = {str(r.get("reviewed_by") or "") for r in _human}
            _independent = bool(_reviewers) and all(
                _rv and not any(_t in _rv.lower() for _t in FORBIDDEN_REVIEWER_TOKENS)
                for _rv in _reviewers)
            # ★493.42 刀1：错误类型分类统计（human_label=false 的行按 error_type 分组）
            _error_types = {}
            for _r in _human:
                if str(_r.get("human_label") or "").strip() == "false":
                    _et = str(_r.get("error_type") or "其他")
                    _error_types[_et] = _error_types.get(_et, 0) + 1
            _days[_date] = {
                "void": _void,
                "invalid_reason": next((r.get("invalid_reason") for r in _rows
                                        if r.get("invalid_reason")), None),
                "rows": len(_rows), "wrong": _wrong,
                "error_types": _error_types,
                "error_rate": (round(_wrong / len(_machine_known), 4)
                               if _machine_known else None),
                "dated_rows": sum(1 for r in _rows if r.get("review_date") == _date),
                "human_reviewed_rows": len(_human),
                "partial_count": _human_partial,
                "degrade_rate": (round(_human_partial / len(_human), 4)
                                 if _human else None),
                "human_error_rate": (round(_human_err_num / len(_human), 4)
                                     if _human else None),
                "reviewers": sorted(_reviewers),
                "independent_review": _independent and len(_human) == len(_rows)
                and len(_rows) > 0,
                "rotation_index": next((r.get("rotation_index") for r in _rows
                                        if r.get("rotation_index") is not None), None),
                "distinct_ids": len({str(r.get("id")) for r in _rows}),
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
        _d = _days[_dt]
        # 连续日段必须：日历相邻 + 全部行独立盲评 + 人工错误率 <5% + ≥10 不同 id
        _ok = (not _d["void"]
               and _d["independent_review"]
               and _d["human_error_rate"] is not None
               and _d["human_error_rate"] < 0.05
               and _d["rows"] >= _DEFAULT_MIN
               and _d["distinct_ids"] >= _DEFAULT_MIN
               and _d["dated_rows"] == _d["rows"]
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
            "three_day_ok": _best >= 3,
            # ★493.41 刀1：连续 7 天达标判定，且窗口从 D4（20261118）起算，不复用 D1-D3。
            "seven_day_ok": (_best >= 7 and bool(_best_dates)
                             and _best_dates[0] >= "20261118"),
            "seven_day_window_start": "20261118"}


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
    _ap.add_argument("--regenerate", action="store_true",
                     help="按新轮转机制重建当天抽样（只允许当天，保留人工盲评行）")
    _ap.add_argument("--dry-run", action="store_true",
                     help="只打印抽样池统计（non-gold/gold/gold_polluted），不写文件")
    _ns = _ap.parse_args()
    if _ns.summary:
        _s = summary(_ns.monitor or None, _ns.today or None)
        print(json.dumps(_s, ensure_ascii=False, indent=2))
        return 0
    if _ns.dry_run:
        # ★493.37 刀2：抽样池自检——确认非 gold 为主、01/02 污染 gold 被单独隔离。
        _eval = _load_eval(_ns.eval or None)
        _nongold = [r for r in _eval if not r.get("gold")]
        _gold = [r for r in _eval if r.get("gold")]
        _polluted = [r for r in _gold if r.get("gold_polluted")
                     or str(r.get("category") or "") in _GOLD_POLLUTED_CATEGORIES]
        _clean_gold = [r for r in _gold if r not in _polluted]
        print(json.dumps({
            "total": len(_eval), "nongold": len(_nongold),
            "gold": len(_gold), "gold_polluted": len(_polluted),
            "gold_clean": len(_clean_gold),
            "sample_pool": "nongold", "dry_run": True,
        }, ensure_ascii=False, indent=2))
        return 0
    _r = create_daily(_ns.date or None, _ns.min, _ns.monitor or None,
                      _ns.eval or None, _ns.refresh, _ns.today or None,
                      _ns.regenerate)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
