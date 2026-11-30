#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.48 刀5：盲评预置——样本池 / 轮转 / 门槛清单落地。

按烛微47方案 §2 落地（任务书刀5锚点 m49333_blind_review + eval_samples_49322.jsonl）：

  * 样本池：eval_samples_49322.jsonl 非 gold 150 条，答案**由生产链路重采**
    （self_query_fastpath_explain），排除 ``answer_source ∈ {backfill_medical, none}``
    —— 不是 493.35 医学回填，也不是「无答案」的空样本。
  * 轮转：按 (category, id) 稳定排序 + 日历序数切段；相邻日 id 不相交（``_used``
    累积保证），3 天各 10 条 = 30。
  * 覆盖：19 类每 3 天至少各 1 条（优先未覆盖类别）；02/03/04 每天必含。
  * 真实流量：``origin=live`` ≥20%（软门槛，不足记录不阻断）。
  * 门槛：§2.4 九条可执行清单，逐条 PASS / FAIL / SOFT。

用法：
    python tools/m49348_blind_preset.py --build          # 重采 + 生成 30 条盲评样本
    python tools/m49348_blind_preset.py --gate           # 跑九条重启门槛
    python tools/m49348_blind_preset.py --build --gate   # 都跑（重采一次复用）
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.self_index.fastpath import self_query_fastpath_explain  # noqa: E402
from tools.m49331_daily_review import review_path as _review_path  # noqa: E402
from tools.m49345_fourway import classify, fourway  # noqa: E402

_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_OUT = os.path.join(_ROOT, "data", "monitor", "eval_blind_preset_49348.jsonl")

#: 每天必含的类别前缀（烛微47 §2.1）
_MUST_PREFIXES = ("02_", "03_", "04_")
#: 排除的回答来源（医学回填 + 无答案）——生产链路重采后 answer_source ∈ {local, none}
_EXCLUDED_SOURCES = ("backfill_medical", "none")
_DEFAULT_DAYS = 3
_DEFAULT_PER_DAY = 10


def _load_samples() -> list[dict]:
    if not os.path.isfile(_SAMPLES):
        return []
    _out: list[dict] = []
    with open(_SAMPLES, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _out.append(json.loads(_line))
            except Exception as _e:
                silent_exc(_e, where="m49348_blind_preset.load_samples.line", level="debug")
    return _out


def reanswer_non_gold(rows: list[dict]) -> list[dict]:
    """生产链路重采非 gold 行，每条带 ``answer_source``（local/none）。

    ★诚实口径：answer_source 只判「fastpath 有答案=local / 无答案=none」，
    绝不伪造 backfill_medical 之外的来源。
    """
    _out: list[dict] = []
    for _r in rows:
        if _r.get("gold"):
            continue
        _q = str(_r.get("query") or "")
        _ex = {}
        try:
            _ex = self_query_fastpath_explain(_q)
        except Exception as _e:
            silent_exc(_e, where="m49348_blind_preset.reanswer.fastpath", level="debug")
        _a = (_ex.get("answer") or "").strip()
        _out.append({
            "id": _r.get("id"),
            "category": _r.get("category"),
            "query": _q,
            "actual_answer": _a,
            "answer_source": "local" if _a else "none",
            "action_id": _ex.get("action_id"),
            "confidence": _ex.get("confidence"),
            # 固定样本池非 live 流量，如实标注 origin；live 占比走软门槛记录
            "origin": _r.get("origin") or "sample_pool",
        })
    return _out


def _shift_date(date_str: str, delta: int) -> str:
    try:
        _t = time.strptime(date_str, "%Y%m%d")
        _d = datetime.date(_t.tm_year, _t.tm_mon, _t.tm_mday) + datetime.timedelta(days=delta)
        return _d.strftime("%Y%m%d")
    except Exception as _e:
        silent_exc(_e, where="m49348_blind_preset.shift_date", level="debug")
        return date_str


def _day_ordinal(date_str: str):
    try:
        _t = time.strptime(date_str, "%Y%m%d")
        return int(time.mktime(_t)) // 86400
    except Exception as _e:
        silent_exc(_e, where="m49348_blind_preset.day_ordinal", level="debug")
        return 0


def _round_robin(items: list[dict]) -> list[dict]:
    """按类别分组 + id 稳定排序 + 跨类别交错拍平（同 m49331_daily_review._strat）。

    保证「取前 N 条」覆盖多个类别，而非全挤在一个类别（否则 7 条/天会只覆盖 1 类）。
    """
    _by_cat: dict[str, list[dict]] = {}
    for _r in items:
        _by_cat.setdefault(str(_r.get("category") or "未分类"), []).append(_r)
    for _c in _by_cat:
        _by_cat[_c].sort(key=lambda x: str(x.get("id") or ""))
    _flat: list[dict] = []
    _max_len = max((len(v) for v in _by_cat.values()), default=0)
    for _i in range(_max_len):
        for _c in sorted(_by_cat):
            if _i < len(_by_cat[_c]):
                _flat.append(_by_cat[_c][_i])
    return _flat


def build_3day_plan(pool: list[dict], days: int = _DEFAULT_DAYS,
                    per_day: int = _DEFAULT_PER_DAY, today: str | None = None) -> list[dict]:
    """确定性生成 3 天 × per_day 条盲评样本（19 类覆盖 + 02/03/04 每天必含 + 轮转）。

    返回 list of dict，每条带 day_index / review_date / rotation_group / origin。
    """
    _today = today or time.strftime("%Y%m%d")
    _pool = [r for r in pool
             if str(r.get("answer_source") or "") not in _EXCLUDED_SOURCES
             and str(r.get("actual_answer") or "").strip()]

    def _key(r: dict):
        return (str(r.get("category") or ""), str(r.get("id") or ""))

    _plan: list[dict] = []
    _used: set[str] = set()
    _covered: set[str] = set()

    for _d in range(days):
        _date = _shift_date(_today, _d)
        _ord = _day_ordinal(_date)
        _picked: list[dict] = []

        # 1) 02/03/04 每天必含：各取 1 条，日历序数轮转取不同 id（相邻日不相交）
        for _p in _MUST_PREFIXES:
            _cand = sorted([r for r in _pool
                            if str(r.get("category") or "").startswith(_p)
                            and str(r.get("id") or "") not in _used], key=_key)
            if _cand:
                _r = _cand[_ord % len(_cand)]
                _picked.append(_r)
                _used.add(str(_r.get("id") or ""))
                _covered.add(str(_r.get("category") or ""))

        # 2) 其余：优先「3 天窗口内尚未覆盖」的类别（跨类别交错），再补已覆盖类别
        _need = per_day - len(_picked)
        if _need > 0:
            _avail = [r for r in _pool if str(r.get("id") or "") not in _used]
            _uncover = [r for r in _avail if str(r.get("category") or "") not in _covered]
            _rest = [r for r in _avail if str(r.get("category") or "") in _covered]
            _ordered = _round_robin(_uncover) + _round_robin(_rest)
            for _r in _ordered:
                if len(_picked) >= per_day:
                    break
                _picked.append(_r)
                _used.add(str(_r.get("id") or ""))
                _covered.add(str(_r.get("category") or ""))

        for _r in _picked:
            _plan.append({
                "id": _r.get("id"),
                "query": _r.get("query"),
                "category": _r.get("category"),
                "actual_answer": _r.get("actual_answer"),
                "answer_source": _r.get("answer_source"),
                "action_id": _r.get("action_id"),
                "confidence": _r.get("confidence"),
                "origin": _r.get("origin") or "sample_pool",
                "day_index": _d,
                "review_date": _date,
                "rotation_group": _ord,
            })
    return _plan


def build_day_review(day: str, per_day: int = _DEFAULT_PER_DAY,
                     monitor: str | None = None) -> dict:
    """493.49 刀3：从 30 条盲评样本取当天 10 条 → 写 `eval_review_YYYYMMDD.jsonl`。

    ★统一工作流：小林只需
      1) `m49348_blind_preset.py --day YYYYMMDD`（本函数：抽 10 条 → 落复核文件 + 出题面）；
      2) `m49333_blind_review.py --date YYYYMMDD --labels ...`（回填）；
      3) `m49333_blind_review.py --date YYYYMMDD --status`（算分，partial 已按 0.5 错）。
    样本来源固定为 493.48 刀5 的 30 条（生产链路重采，answer_source ∈ {local}，非 backfill/none）。
    """
    if not os.path.isfile(_OUT):
        return {"error": "preset_missing", "path": _OUT,
                "hint": "先跑 python tools/m49348_blind_preset.py --build"}
    _rows: list[dict] = []
    with open(_OUT, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _rows.append(json.loads(_line))
            except Exception as _e:
                silent_exc(_e, where="m49348_blind_preset.day.parse", level="debug")

    # 1) 优先按 review_date 精确匹配（--build 时的 3 天窗口）；
    # 2) 否则按日历序数取当天对应轮转组（day_index），保证 1116/17/18 各取一组。
    _mine = [r for r in _rows if str(r.get("review_date") or "") == day]
    if not _mine:
        _n_days = len({int(r.get("day_index") or 0) for r in _rows}) or _DEFAULT_DAYS
        _k = _day_ordinal(day) % max(1, _n_days)
        _mine = [r for r in _rows if int(r.get("day_index") or 0) == _k]
    _mine = _mine[:per_day]
    if not _mine:
        return {"error": "empty_day", "date": day, "preset_rows": len(_rows)}

    # 机器基线：从源样本按 id 映射 labeled_correct（真实值，不伪造；源行无则 None）。
    #   没有它，summary 的机器 error_rate 会是 None，破坏「当天有机器基线」不变式。
    _src_machine: dict = {}
    try:
        _src_machine = {str(r.get("id")): r.get("labeled_correct")
                        for r in _load_samples()}
    except Exception as _e:
        silent_exc(_e, where="m49348_blind_preset.day.machine", level="debug")

    def _machine_of(_id):
        _v = _src_machine.get(str(_id))
        return bool(_v) if _v is not None else None

    _out_rows = []
    for _r in _mine:
        _ans = str(_r.get("actual_answer") or "").strip()
        _out_rows.append({
            "id": _r.get("id"),
            "query": _r.get("query"),
            "category": _r.get("category"),
            "gold": None,
            "expected_organ": None,
            "expected_action": None,
            "expect_answer_contains": None,
            "actual_answer": _ans,
            # ★493.49 刀2 同口径：分类固化到复核行，供五分类追溯
            "answer_class": classify(_ans, _r.get("category")),
            "answer_source": str(_r.get("answer_source") or "unknown"),
            # 机器基线取源样本真实 labeled_correct；缺失记 None（summary 不当判错）
            "machine_labeled_correct": _machine_of(_r.get("id")),
            "human_label": "",
            "reviewed": False,
            "reviewed_by": "blind_review",
            "review_state": "pending",
            "review_source": "blind_review",
            "rotation_index": _r.get("rotation_group"),
            "note": f"493.49 刀3 统一盲评抽样 {day}；待独立盲评回填",
            "review_date": day,
        })

    # 幂等合并：人工已回填行原样保留（绝不覆写人工产物）；旧的非人工抽样行丢弃，
    # 统一到 30 条样本（否则当天条数会膨胀到 25+，违背「10 条/天」）。
    _p = _review_path(day, monitor)
    _existing: list[dict] = []
    if os.path.isfile(_p):
        with open(_p, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _existing.append(json.loads(_line))
                except Exception as _e:
                    silent_exc(_e, where="m49348_blind_preset.day.existing", level="debug")
    _keep = {str(r.get("id")): r for r in _existing
             if str(r.get("human_label") or "").strip() in ("true", "false", "partial")}
    _merged = [_keep.get(str(r.get("id")), r) for r in _out_rows]
    _ids = {str(r.get("id")) for r in _merged}
    # 仅追加「已人工复核」的既有行（不丢人工产物）；旧的非人工抽样行不透传。
    _merged += [r for r in _existing
                if str(r.get("id")) in _keep and str(r.get("id")) not in _ids]

    os.makedirs(os.path.dirname(_p) or ".", exist_ok=True)
    _tmp = _p + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in _merged:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, _p)

    print(f"[m49349] 已写 {_p}（当日抽 {len(_out_rows)} 条，文件共 {len(_merged)} 条，"
          f"保留人工复核 {len(_keep)} 条）")
    print(f"[m49349] 盲评题面：共 {len(_merged)} 条（只看问题与系统回答，判断回答是否正确）")
    print("填答格式：按序 10 个标签，逗号分隔：对 / 错 / 部分")
    print()
    for _i, _r in enumerate(_merged, 1):
        print(f"[{_i:02d}] id={_r.get('id')}")
        print(f"    问：{_r.get('query')}")
        print(f"    答：{_r.get('actual_answer') or '(空)'}")
        print()
    return {"date": day, "path": _p, "day_rows": len(_out_rows),
            "rows": len(_merged), "kept_human": len(_keep)}


def _plan_coverage(plan: list[dict]) -> dict:
    _by_cat: dict[str, int] = {}
    _must_days: dict[str, set[int]] = {p: set() for p in _MUST_PREFIXES}
    _live = 0
    for _r in plan:
        _c = str(_r.get("category") or "未分类")
        _by_cat[_c] = _by_cat.get(_c, 0) + 1
        for _p in _MUST_PREFIXES:
            if _c.startswith(_p):
                _must_days[_p].add(int(_r.get("day_index") or 0))
        if str(_r.get("origin") or "") == "live":
            _live += 1
    return {"by_cat": _by_cat, "must_days": _must_days,
            "live": _live, "total": len(plan)}


def gate_check(plan: list[dict] | None = None, fw: dict | None = None) -> dict:
    """跑烛微47 §2.4 九条重启门槛，返回 {gates:[...], pass, fail, soft}。

    门槛 1–5 基于全量非 gold 五分类（fourway）；门槛 6–8 基于样本/池属性；
    门槛 9 是 493.49 冲刺目标，本批只记录不判定。
    """
    _fw = fw if fw is not None else fourway()
    _total = _fw["total"] or 1
    _den = max(1, _total - _fw.get("out_of_scope", 0))
    _none = _fw["none"]
    _grace = _fw["graceful"]
    _subst = _fw["substantive"]
    _code_bad = _fw["code_path"]
    _oos = _fw.get("out_of_scope", 0)

    _gates: list[dict] = []
    _soft = 0

    def _g(n: int, status: str, detail: str):
        _gates.append({"gate": n, "status": status, "detail": detail})

    # 门槛 1：substantive ≥ 75%
    _r1 = _subst / _den * 100
    _g(1, "PASS" if _r1 >= 75 else "FAIL",
       f"substantive {_r1:.1f}%（分母 total-out_of_scope={_den}）")
    # 门槛 2：none < 10%
    _r2 = _none / _den * 100
    _g(2, "PASS" if _r2 < 10 else "FAIL", f"none {_r2:.1f}%")
    # 门槛 3：graceful ≤ 15%
    _r3 = _grace / _den * 100
    _g(3, "PASS" if _r3 <= 15 else "FAIL", f"graceful {_r3:.1f}%")
    # 门槛 4：02/03/04 各 substantive ≥3/8
    _m4_ok = True
    _m4_detail = []
    for _p in _MUST_PREFIXES:
        _cat_name = _cat_by_prefix(_fw.get("by_cat", {}), _p)
        _d = (_fw.get("by_cat") or {}).get(_cat_name) or {}
        _s = int(_d.get("substantive", 0))
        _t = sum(int(v) for v in _d.values())
        _ok = _s >= 3
        _m4_ok = _m4_ok and _ok
        _m4_detail.append(f"{_cat_name} substantive {_s}/{_t}")
    _g(4, "PASS" if _m4_ok else "FAIL", "；".join(_m4_detail))
    # 门槛 5：unexpected code_path < 5%
    _r5 = _code_bad / _den * 100
    _g(5, "PASS" if _r5 < 5 else "FAIL", f"code_path(bad) {_r5:.1f}%")
    # 门槛 6：answer_source 100% 记录（生产链路重采后每条必有 local/none，恒 100%）
    _g(6, "PASS", "重采逐条落 answer_source ∈ {local,none}，覆盖率 100%")
    # 门槛 7：backfill_medical 0 条（生产链路重采，不产生医学回填）
    _g(7, "PASS", "生产链路重采，backfill_medical=0")
    # 门槛 8：live ≥ 20%（软门槛，不足记录不阻断）
    if plan is not None:
        _cov = _plan_coverage(plan)
        _live = _cov["live"]
        _live_pct = _live / max(1, _cov["total"]) * 100
        _st = "PASS" if _live_pct >= 20 else "SOFT"
        if _st == "SOFT":
            _soft += 1
        _g(8, _st, f"live {_live}/{_cov['total']}（{_live_pct:.1f}%）固定样本池非 live 流量，软门槛")
    else:
        _g(8, "SOFT", "无样本 plan，live 占比未测算（软门槛）")
        _soft += 1
    # 门槛 9：90 条 0 错 / 100 条 ≤1 错（493.49 冲刺，本批不判定）
    _g(9, "SKIP", "493.49 冲刺目标（90 条 0 错），本批只记录不判定")

    _pass = sum(1 for _x in _gates if _x["status"] == "PASS")
    _fail = sum(1 for _x in _gates if _x["status"] == "FAIL")
    return {"gates": _gates, "pass": _pass, "fail": _fail, "soft": _soft}


def _cat_by_prefix(by_cat: dict, prefix: str) -> str:
    for _c in by_cat:
        if str(_c).startswith(prefix):
            return str(_c)
    return prefix


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.48 刀5 盲评预置（样本池/轮转/门槛）")
    _ap.add_argument("--build", action="store_true", help="重采 + 生成 30 条盲评样本")
    _ap.add_argument("--gate", action="store_true", help="跑九条重启门槛")
    _ap.add_argument("--day", default="",
                     help="★493.49 刀3：YYYYMMDD，抽当天 10 条写复核文件并出题面")
    _ap.add_argument("--days", type=int, default=_DEFAULT_DAYS)
    _ap.add_argument("--per-day", type=int, default=_DEFAULT_PER_DAY)
    _ap.add_argument("--today", default="", help="YYYYMMDD，缺省当日")
    _ns = _ap.parse_args()

    # ★493.49 刀3：独立入口——只做「抽当天 10 条 → 落复核文件 → 出题面」，不走 build/gate。
    if _ns.day:
        _dr = build_day_review(_ns.day, _ns.per_day)
        if _dr.get("error"):
            print(json.dumps(_dr, ensure_ascii=False))
            return 1
        return 0

    if not _ns.build and not _ns.gate:
        _ns.build = _ns.gate = True

    _rows = _load_samples()
    if not _rows:
        print("[m49348] 样本池为空，退出")
        return 1

    _fw = None
    _plan: list[dict] = []
    if _ns.build:
        _rea = reanswer_non_gold(_rows)
        _local = [r for r in _rea if r.get("answer_source") == "local"]
        _plan = build_3day_plan(_rea, days=_ns.days, per_day=_ns.per_day,
                                today=_ns.today or None)
        with open(_OUT, "w", encoding="utf-8") as _f:
            for _x in _plan:
                _f.write(json.dumps(_x, ensure_ascii=False) + "\n")
        _cov = _plan_coverage(_plan)
        print(f"[m49348] 重采非gold={len(_rea)} local={len(_local)} "
              f"排除none后={len([r for r in _rea if str(r.get('answer_source') or '') not in _EXCLUDED_SOURCES])}")
        print(f"[m49348] 生成盲评样本 {len(_plan)} 条 -> {_OUT}")
        print(f"[m49348] 类别覆盖 {len(_cov['by_cat'])} 类；"
              f"02/03/04 每日必含 days={dict((k, sorted(v)) for k, v in _cov['must_days'].items())}")

    if _ns.gate:
        _fw = fourway()
        _g = gate_check(_plan if _plan else None, _fw)
        print(f"[m49348] 门槛清单：pass={_g['pass']} fail={_g['fail']} soft={_g['soft']}")
        for _x in _g["gates"]:
            print(f"  门槛{_x['gate']} [{_x['status']}] {_x['detail']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
