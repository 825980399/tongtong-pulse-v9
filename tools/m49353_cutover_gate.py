#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.53 刀7：切主笔 8 项门禁自动判。

只读各数据源 + 一个 readonly 沙盒模拟，输出 8 项 pass/fail 与未达标清单。
**不自动切 100%**（切主笔由小林决策）。

8 项（烛微 §四）：
  1 WAL 崩溃恢复   ← tmp/m49353_wal_replay_drill.json + tmp/m49352_crash_loop.json
  2 readonly 硬闸  ← 沙盒构造「manifest 领先」→ recover readonly → commit 被拒
  3 盲评 90 条 0 错 ← data/monitor/eval_review_*.jsonl（人工回填行）
  4 灰度 S4 100%   ← config pct + 最新日报 §8
  5 性能 p95 ≤1.2× ← 最新日报 §8（需对照基线）
  6 稳定 7 天/RSS  ← data/monitor/health_snapshot.json
  7 降级           ← tmp/m49351_fault_llm_network_down.json
  8 回滚           ← m49351_gray_ramp_plan.json + tmp/m49353_rollback_drill.json
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_TMP = os.path.join(_ROOT, "tmp")
_DATA = os.path.join(_ROOT, "data")


def _read_json(path: str):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.read_json", level="debug")
        return None


def _latest_report() -> str:
    _ps = sorted(glob.glob(os.path.join(_DATA, "monitor",
                                        "observation_7d_daily_report_*.md")))
    return _ps[-1] if _ps else ""


def _report_gray() -> dict:
    _p = _latest_report()
    if not _p:
        return {}
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            _s = _f.read()
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.report", level="debug")
        return {}
    _out = {"report": os.path.basename(_p)}
    _m = re.search(r"灰度比例：.*?=(\d+)", _s)
    if _m:
        _out["pct"] = int(_m.group(1))
    _m = re.search(r"灰度命中率：([\d.]+)%", _s)
    if _m:
        _out["hit_rate"] = float(_m.group(1))
    _m = re.search(r"延迟 p95：([\d.]+) ms", _s)
    if _m:
        _out["p95_ms"] = float(_m.group(1))
    _m = re.search(r"样本门槛：(\w+)", _s)
    if _m:
        _out["sample_gate"] = _m.group(1)
    return _out


# ── 1 WAL 崩溃恢复 ──
def _gate1() -> tuple[bool, str]:
    _drill = _read_json(os.path.join(_TMP, "m49353_wal_replay_drill.json"))
    _loop = _read_json(os.path.join(_TMP, "m49352_crash_loop.json"))
    _miss = []
    if not (_drill and _drill.get("passed")):
        _miss.append("wal_replay_drill 未通过/缺失")
    if not (_loop and _loop.get("passed")):
        _miss.append("crash_loop 未通过/缺失")
    if _miss:
        return False, "；".join(_miss)
    return True, (f"drill wal_replay v{_drill.get('actual_version')} + "
                  f"crash_loop {_loop.get('final_version')} 次单调")


# ── 2 readonly 硬闸（沙盒） ──
def _gate2() -> tuple[bool, str]:
    from nucleus.state_committer import StateCommitter
    _t = tempfile.mkdtemp(prefix="m49353_gate2_")
    _mk = lambda: StateCommitter(os.path.join(_t, "lf.json"),
                                 wal_path=os.path.join(_t, "lf.wal"),
                                 manifest_path=os.path.join(_t, "manifest.json"))
    _c = _mk()
    _c.commit({"a": 1})
    _mf_p = os.path.join(_t, "manifest.json")
    _mf = _read_json(_mf_p) or {}
    _mf["version"] = 99
    _mf["last_seq"] = 99
    with open(_mf_p, "w", encoding="utf-8") as _f:
        json.dump(_mf, _f)
    _r = _mk().recover()
    _c2 = _mk()
    _r2 = _c2.recover()
    _w = _c2.commit({"b": 2})
    _v_before = (_c2.read() or {}).get("version")
    _ok = (_r2.get("readonly") is True
           and _w.get("version") is None
           and _w.get("reason") == "manifest_ahead_readonly"
           and _v_before == 1)
    return _ok, (f"manifest v99 → readonly，commit 被拒（version={_w.get('version')}，"
                 f"状态仍 v{_v_before}）" if _ok
                 else f"readonly 未硬拦：recover={_r2.get('reason')} commit={_w}")


# ── 3 盲评 90 条 ──
# ★493.55 刀1（烛微 E3-E6）：旧实现 glob 所有 eval_review_*.jsonl、只按 human_label 过滤，
#   把「1113 旧假复核（工具代填 10×true）+ 49324 旧固定文件（20×true）+ void 行」全灌进来，
#   40 条凑到 90 门槛上，报出「40/90、error 3.75%」的假值。真实仅 1116 的 10 条有效
#   （7 true + 3 partial → error 15%、partial 30%）。
#   本刀四道过滤：①文件名严格 eval_review_<8位日期>.jsonl；②排除工具代填（非人工复核）；
#   ③排除 void 行；④human_label ∈ {true,false,partial}。
_REVIEW_FILE_RE = re.compile(r"^eval_review_(\d{8})\.jsonl$")
_NON_HUMAN_REVIEWERS = frozenset({"m49331_daily_review", "m49333_blind_review",
                                  "blind_review", "system"})


def _gate3() -> tuple[bool, str]:
    _rows = []
    _skip = {"filename": 0, "tool": 0, "void": 0, "no_label": 0}
    for _p in glob.glob(os.path.join(_DATA, "monitor", "eval_review_*.jsonl")):
        if not _REVIEW_FILE_RE.match(os.path.basename(_p)):
            _skip["filename"] += 1          # 49324 旧固定文件、*_recheck 等
            continue
        try:
            with open(_p, encoding="utf-8") as _f:
                for _l in _f:
                    _l = _l.strip()
                    if not _l:
                        continue
                    try:
                        _r = json.loads(_l)
                    except Exception as _e:  # noqa: BLE001
                        silent_exc(_e, where="m49353_cutover_gate.blind", level="debug")
                        continue
                    if _r.get("void"):
                        _skip["void"] += 1
                        continue
                    if str(_r.get("reviewed_by") or "").strip() in _NON_HUMAN_REVIEWERS:
                        _skip["tool"] += 1      # 1113 工具代填的旧假复核
                        continue
                    if str(_r.get("human_label") or "").strip() not in ("true", "false", "partial"):
                        _skip["no_label"] += 1  # 1114/1115/1117 空标签
                        continue
                    _rows.append(_r)
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49353_cutover_gate.blind_read", level="debug")
    _n = len(_rows)
    _excl = (f"；已排除 文件名×{_skip['filename']} / 工具代填×{_skip['tool']} / "
             f"void×{_skip['void']} / 空标签×{_skip['no_label']}")
    if _n == 0:
        return False, "盲评样本 0 条（需 ≥90）" + _excl
    _false = sum(1 for _r in _rows if str(_r.get("human_label")).strip() == "false")
    _partial = sum(1 for _r in _rows if str(_r.get("human_label")).strip() == "partial")
    _err = (_false + 0.5 * _partial) / _n
    _ok = _n >= 90 and _err < 0.05 and (_partial / _n) <= 0.10
    return _ok, (f"样本 {_n}/90，error={_err:.1%}（<5%），partial={_partial / _n:.1%}（≤10%）"
                 f"{'' if _ok else ' —— 样本不足或超阈'}" + _excl)


# ── 4 灰度 S4 ──
def _gate4() -> tuple[bool, str]:
    try:
        import config as _c
        _pct = int(getattr(_c, "M49345_FASTPATH_GRAY_PERCENT", 0) or 0)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.gray_cfg", level="debug")
        _pct = 0
    _g = _report_gray()
    _rep_pct = _g.get("pct", _pct)
    _req = int(_g.get("hit_rate", 0) or 0)
    _miss = []
    if _rep_pct < 100:
        _miss.append(f"pct={_rep_pct}（需 100）")
    if _g.get("hit_rate") is None:
        _miss.append("日报缺灰度命中率（需 ≥1000 请求）")
    if "sample_gate" in _g and _g["sample_gate"] == "insufficient":
        _miss.append("样本门槛 insufficient（gray≥10 或 shadow≥30）")
    _miss.append("需连续 ≥7 天（当前无 7 天记录）") if not _miss else None
    _ok = not _miss
    return _ok, ("S4 100% 且 ≥7 天/≥1000 请求、标记可用" if _ok
                 else "；".join(_miss) + f"（日报 pct={_rep_pct}, hit_rate={_g.get('hit_rate')}）")


# ── 5 性能 ──
def _read_jsonl(path: str) -> list[dict]:
    """读 jsonl（坏行跳过，只读）。"""
    _out: list[dict] = []
    if not os.path.isfile(path):
        return _out
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49353_cutover_gate.jsonl", level="debug")
                    continue
                if isinstance(_r, dict):
                    _out.append(_r)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.jsonl_read", level="warning")
    return _out


def _p95(vals: list) -> float:
    """p95（nearest-rank，样本已排序）。"""
    if not vals:
        return 0.0
    return float(vals[min(len(vals) - 1, int(len(vals) * 0.95))])


def _gate5() -> tuple[bool, str]:
    """★493.55 刀3（烛微裁决点 2）：不再硬编码 False，用影子期 p95 做对照基线。

    口径：
      * **快路径样本** = 影子行 `answer_source ∈ {local_gray, local_full}` 的 `elapsed_ms`；
      * **影子基线**   = `answer_source` 为空且 `would_answer` 非空的行（有答案但未采用）；
      * 比值 = 快路径 p95 / 影子基线 p95，**≤1.2 为 PASS**；
      * 任一类 <5 条 → 明确输出「基线缺失」+ 取数路径（不误判 FAIL、也不隐式 PASS）。
    """
    _shadow_p = os.path.join(_DATA, "monitor", "self_query_shadow.jsonl")
    _rows = _read_jsonl(_shadow_p)
    _gray_src = ("local_gray", "local_full")
    _fast = sorted(int(r["elapsed_ms"]) for r in _rows
                   if str(r.get("answer_source") or "") in _gray_src
                   and isinstance(r.get("elapsed_ms"), (int, float)))
    _base = sorted(int(r["elapsed_ms"]) for r in _rows
                   if str(r.get("answer_source") or "") not in _gray_src
                   and isinstance(r.get("elapsed_ms"), (int, float))
                   and r.get("would_answer") is not None)
    _g = _report_gray()
    if len(_fast) < 5 or len(_base) < 5:
        return False, (f"基线缺失：快路径样本 {len(_fast)} 条 / 影子基线 {len(_base)} 条"
                       f"（各需 ≥5）；取数 {os.path.relpath(_shadow_p, _ROOT)}"
                       f"（answer_source + elapsed_ms + would_answer）；"
                       f"日报 p95={_g.get('p95_ms')}ms")
    _pf, _pb = _p95(_fast), _p95(_base)
    if _pb <= 0:
        return False, f"基线缺失：影子基线 p95=0（样本异常，取数 {os.path.relpath(_shadow_p, _ROOT)}）"
    _ratio = _pf / _pb
    _ok = _ratio <= 1.2
    return _ok, (f"快路径 p95={_pf:.0f}ms / 影子基线 p95={_pb:.0f}ms"
                 f" = {_ratio:.2f}×（≤1.2×）；快 {len(_fast)} 条 / 基线 {len(_base)} 条")


# ── 6 稳定 ──
def _gate6() -> tuple[bool, str]:
    _snap = _read_json(os.path.join(_DATA, "monitor", "health_snapshot.json")) or {}
    # ★493.55 刀2（烛微 E7-E8）：真实字段在 `memory` 子对象——
    #   `memory.uptime_sec` / `memory.process_rss_mb`；旧实现读顶层 `uptime_sec` 与
    #   `memory_pressure.rss_mb`（都不存在）⇒ 恒 0、gate6 永远 FAIL。
    _mem = _snap.get("memory") or {}
    _up = _mem.get("uptime_sec") or _snap.get("uptime_sec") or _snap.get("uptime") or 0
    _rss = (_mem.get("process_rss_mb") or _mem.get("rss_mb")
            or (_snap.get("memory_pressure") or {}).get("rss_mb") or 0)
    try:
        _up = float(_up)
        _rss = float(_rss)
    except (TypeError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.gate6.uptime", level="debug")
        _up = _rss = 0.0
    # ★493.54 刀6：接入心跳 drill 证据（gap 已达标，但 7 天连续运行仍缺）
    _hb = _read_json(os.path.join(_TMP, "m49354_heartbeat_drill.json"))
    _hb_txt = ""
    if _hb:
        _hb_txt = (f"；心跳 drill：{_hb.get('actual_beats')} 拍、"
                   f"中位 gap {_hb.get('median_gap')}s / 限 {_hb.get('gap_limit_2x')}s、"
                   f"skipped={_hb.get('sched_skipped')}"
                   f"（{'OK' if _hb.get('passed') else 'FAIL'}，仍需 7 天连续运行）")
    _ok = _up >= 7 * 86400 and 0 < _rss < 12 * 1024
    if _ok:
        return True, f"uptime={_up / 86400:.1f} 天，rss={_rss:.0f}MB{_hb_txt}"
    _base = (f"uptime={_up / 86400:.1f} 天（需 ≥7），rss={_rss:.0f}MB（<12GB）"
             if _up or _rss else "health_snapshot 缺 uptime/rss（需 ≥7 天运行记录）")
    return False, _base + _hb_txt


# ── 7 降级 ──
def _gate7() -> tuple[bool, str]:
    _r = _read_json(os.path.join(_TMP, "m49351_fault_llm_network_down.json"))
    _ok = bool(_r and _r.get("passed"))
    return _ok, ("llm_network_down 场景通过" if _ok
                 else "缺 tmp/m49351_fault_llm_network_down.json 或未通过")


# ── 8 回滚 ──
def _gate8() -> tuple[bool, str]:
    _plan = _read_json(os.path.join(_DATA, "monitor", "m49351_gray_ramp_plan.json")) or {}
    _has_action = bool(_plan.get("rollback_action"))
    # ★493.54 刀6：优先读本批回滚演练（m49354），回退 493.53 的旧记录
    _drill = (_read_json(os.path.join(_TMP, "m49354_rollback_drill.json"))
              or _read_json(os.path.join(_TMP, "m49353_rollback_drill.json")))
    _miss = []
    if not _has_action:
        _miss.append("灰度计划缺 rollback_action")
    if not (_drill and _drill.get("passed")):
        _miss.append("缺回滚演练记录（tmp/m49354_rollback_drill.json）")
    _txt = "pct=0 + 开关 + 演练记录齐全"
    if _drill and _drill.get("passed"):
        _txt += (f"（演练：pct={_drill.get('pct_before')}→{_drill.get('pct_after')}，"
                 f"local {_drill.get('local_before')}→{_drill.get('local_after')}）")
    return (not _miss), (_txt if not _miss else "；".join(_miss))


# 每项证据来源（493.54 刀6：验收要求「输出每项证据来源」）
_EVIDENCE = {
    1: "tmp/m49353_wal_replay_drill.json + tmp/m49352_crash_loop.json",
    2: "沙盒：StateCommitter.recover + commit（manifest v99 领先）",
    3: "data/monitor/eval_review_*.jsonl（人工回填行，partial 按 0.5 错）",
    4: "config.M49345_FASTPATH_GRAY_PERCENT + 最新日报 §8",
    5: "最新日报 §8（延迟 p95 + 对照基线）",
    6: "data/monitor/health_snapshot.json（uptime/rss）+ tmp/m49354_heartbeat_drill.json",
    7: "tmp/m49351_fault_llm_network_down.json",
    8: "data/monitor/m49351_gray_ramp_plan.json + tmp/m49354_rollback_drill.json",
}

_GATES = [
    (1, "WAL 崩溃恢复", _gate1),
    (2, "readonly 硬闸", _gate2),
    (3, "盲评 90 条 0 错", _gate3),
    (4, "灰度 S4 100%", _gate4),
    (5, "性能 p95", _gate5),
    (6, "稳定 7 天/RSS", _gate6),
    (7, "降级", _gate7),
    (8, "回滚", _gate8),
]


def main() -> int:
    _res = []
    for _n, _name, _fn in _GATES:
        try:
            _ok, _detail = _fn()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where=f"m49353_cutover_gate.gate{_n}", level="warning")
            _ok, _detail = False, f"检查异常: {type(_e).__name__}"
        _res.append({"gate": _n, "name": _name, "passed": bool(_ok),
                     "detail": _detail, "evidence": _EVIDENCE.get(_n, "")})
        print("[%d] %-4s %-16s %s" % (_n, "PASS" if _ok else "FAIL", _name, _detail))
        print("        证据: %s" % _EVIDENCE.get(_n, "-"))
    _ok_n = sum(1 for _r in _res if _r["passed"])
    print(f"\n[m49353] {_ok_n}/8 达标；未达标 {8 - _ok_n} 项")
    _out = os.path.join(_TMP, "m49353_cutover_gate.json")
    os.makedirs(_TMP, exist_ok=True)
    with open(_out, "w", encoding="utf-8") as _f:
        json.dump({"ts": round(time.time(), 3), "passed": _ok_n,
                   "total": 8, "gates": _res}, _f,
                  ensure_ascii=False, indent=2)
    print(f"[m49353] 报告 {_out}")
    return 0 if _ok_n == 8 else 1


if __name__ == "__main__":
    raise SystemExit(main())
