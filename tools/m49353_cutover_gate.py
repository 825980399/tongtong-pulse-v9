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
    # ★493.60 刀5：manifest v2 的真值在 states.<object>，只改顶层不再触发 ahead
    if isinstance(_mf.get("states"), dict):
        _mf["states"].setdefault("life_state", {})
        _mf["states"]["life_state"]["version"] = 99
        _mf["states"]["life_state"]["last_seq"] = 99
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
# ★493.57 刀2（烛微 E21-E24）：样本必须带真实来源，排除「无来源静态快照」。
#   1117 曾是 11-15 静态样本复制的伪标签（answer_source 缺失），必须挡掉。
_KNOWN_SOURCES = frozenset({"live", "replay", "constructed", "local",
                            "local_gray", "local_full", "backfill_medical"})


def _gate3() -> tuple[bool, str]:
    _rows = []
    _skip = {"filename": 0, "tool": 0, "void": 0, "no_label": 0,
             "no_source": 0, "no_ts": 0, "static_eval": 0}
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
                    # ★493.57：来源必须真实（live/replay/local…），空 = 静态快照伪标签
                    _src = str(_r.get("answer_source") or "").strip()
                    if _src not in _KNOWN_SOURCES:
                        _skip["no_source"] += 1
                        continue
                    # ★493.58 刀6（烛微 E10/E29）：`local` + 无 ts + 无 proc_gen
                    #   = 11-15 静态样本（1116），不是 live，禁止进 gate3 分母。
                    if (_src == "local" and _r.get("ts") is None
                            and not _r.get("proc_gen")):
                        _skip["static_eval"] += 1
                        continue
                    # ★493.58 刀6：只认「有 ts 或 proc_gen」的真实样本（review_date 不算）
                    if _r.get("ts") is None and not _r.get("proc_gen"):
                        _skip["no_ts"] += 1
                        continue
                    if str(_r.get("human_label") or "").strip() not in ("true", "false", "partial"):
                        _skip["no_label"] += 1  # 1114/1115/1117 空标签
                        continue
                    _rows.append(_r)
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="m49353_cutover_gate.blind_read", level="debug")
    _n = len(_rows)
    _excl = (f"；已排除 文件名×{_skip['filename']} / 工具代填×{_skip['tool']} / "
             f"void×{_skip['void']} / 无来源×{_skip['no_source']} / "
             f"静态快照×{_skip['static_eval']} / 无时间×{_skip['no_ts']} / "
             f"空标签×{_skip['no_label']}")
    if _n == 0:
        return False, "盲评样本 0 条（需 ≥90）" + _excl
    _false = sum(1 for _r in _rows if str(_r.get("human_label")).strip() == "false")
    _partial = sum(1 for _r in _rows if str(_r.get("human_label")).strip() == "partial")
    _err = (_false + 0.5 * _partial) / _n
    # ★493.83 刀7（活账 #1 ①）：**provenance 判据**——只查「reviewed_by 不是实现者」
    #   等于一人标也放行。现在要求：
    #     ① 每条有效样本必须有 `reviewed_at`（否则无法判断何时标的、无法重放）；
    #     ② 要么有第二评审人交叉记录（`re_reviewed_by` 非空），要么**显式登记**
    #        「单评审已接受」口径文件（口径先钉死，不允许默认放行）。
    _prov_no_at = sum(1 for _r in _rows if _r.get("reviewed_at") is None)
    _prov_re = sum(1 for _r in _rows
                   if str(_r.get("re_reviewed_by") or "").strip())
    _accept_p = os.path.join(_DATA, "monitor", "gate3_single_review_accepted.json")
    _single_accepted = False
    _accept_note = ""
    try:
        if os.path.isfile(_accept_p):
            with open(_accept_p, encoding="utf-8", errors="replace") as _f:
                _ad = json.load(_f)
            if isinstance(_ad, dict):
                _single_accepted = bool(_ad.get("accepted"))
                _accept_note = str(_ad.get("reason") or "")[:60]
    except Exception as _e_ac:  # noqa: BLE001
        silent_exc(_e_ac, where="m49353_cutover_gate.provenance_accept",
                   level="debug")
    _prov_ok = (_prov_no_at == 0) and (_prov_re > 0 or _single_accepted)
    _ok = (_n >= 90 and _err < 0.05 and (_partial / _n) <= 0.10 and _prov_ok)
    # ★493.57：machine_labeled_correct=None 是「未标注」不是「机器判错」
    _machine_known = sum(1 for _r in _rows
                         if _r.get("machine_labeled_correct") is not None)
    _prov_txt = (f"；provenance：reviewed_at 缺 {_prov_no_at} 条，"
                 f"第二评审 {_prov_re}/{_n}"
                 + (f"，单评审已接受（{_accept_note}）" if _single_accepted else "")
                 + ("；**不达标**（补 reviewed_at + 补复评或登记单评审口径）"
                    if not _prov_ok else "；达标"))
    return _ok, (f"样本 {_n}/90，error={_err:.1%}（<5%），partial={_partial / _n:.1%}（≤10%）；"
                 f"机器基线已标注 {_machine_known}/{_n}（None 不计判错）"
                 f"{'' if _ok else ' —— 样本不足/超阈/provenance 不达标'}"
                 f"{_prov_txt}" + _excl)


# ── 4 灰度 S4（★493.58 刀2：只认人工标签，不读 auto passed） ──
def _gate4() -> tuple[bool, str]:
    """按小林裁决：质量门槛用 replay + **人工抽检**，live 只记录。

    ★493.58 刀2（烛微 E9）修 493.57 的纸面通过：493.57 只读 auto 的 `passed`，
    一旦 pct 调到 100、17 条 human_label 全空，也会 PASS。现在必须：
      1. 17 条 human_label **全覆盖**（合理拒答/真错/口径错/待人工复核）；
      2. `reviewed_by` 存在且**不是实现者**（路灯/ludeng/bot 视为无效复核）；
      3. human 重算的真错率 <5%（不读 auto 的 true_error_rate）；
      4. pct>=100；live 仅记录。
    """
    try:
        import config as _c
        _pct = int(getattr(_c, "M49345_FASTPATH_GRAY_PERCENT", 0) or 0)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.gray_cfg", level="debug")
        _pct = 0
    _quality = _read_json(os.path.join(_TMP, "m49357_replay_quality.json")) or {}
    _split_p = str(_quality.get("split_path")
                   or os.path.join(_TMP, "m49357_replay_17_split.jsonl"))
    _items = _read_jsonl(_split_p)
    _labels = ("合理拒答", "真错", "口径错", "待人工复核")
    _human = [_x for _x in _items
              if str(_x.get("human_label") or "").strip() in _labels]
    _reviewers = {str(_x.get("reviewed_by") or "").strip() for _x in _human}
    _bad_reviewer = {_r for _r in _reviewers
                     if _r.lower() in ("", "ludeng", "路灯", "bot", "ai", "auto")}
    _n = len(_items)
    _true_err = sum(1 for _x in _human
                    if str(_x.get("human_label")).strip() == "真错")
    # ★493.59 刀1（星轨实测）：分母必须是 **replay 全集**（150），不是 error_like 子集（17）。
    #   旧口径 7/17=41.18% 永远过不了；正确 7/150=4.67%。优先读 quality.json 的 rows。
    _total = int(_quality.get("rows") or 0) or 150
    _human_rate = (_true_err / _total) if _total else 0.0
    _auto_rate = _quality.get("true_error_rate_pct")
    _rep = _report_gray()
    _live_hit = _rep.get("hit_rate")
    _live_txt = (f"live 命中率 {_live_hit}%（仅记录，不卡）"
                 if _live_hit is not None else "live 无记录（仅记录，不卡）")

    _miss = []
    if _n == 0:
        _miss.append("缺 17 条拆分清单（先跑 m49356_replay_eval.py --split-17）")
    elif len(_human) < _n:
        _miss.append(f"human_label 未覆盖 {len(_human)}/{_n}（auto 不得放行）")
    elif _bad_reviewer:
        _miss.append(f"reviewed_by 无效/缺失（{sorted(_bad_reviewer)}，需独立评审人）")
    if _n and len(_human) >= _n and _human_rate >= 0.05:
        _miss.append(f"human 真错率 {_true_err}/{_total}={_human_rate:.2%} ≥5%")
    if _pct < 100:
        _miss.append(f"pct={_pct}（未放量到 100）")
    _q_txt = (f"human 真错 {_true_err}/{_total}（{_human_rate:.2%}，分母=replay 全集），"
              f"auto 初判 {_auto_rate}%（不采信），评审人 {sorted(_reviewers) or '无'}")
    if not _miss:
        return True, f"S4 100% + 人工标签质量通过；{_q_txt}；{_live_txt}"
    return False, "；".join(_miss) + f"；{_q_txt}；{_live_txt}"


def _m49365_flag(name: str, default: bool = False) -> bool:
    """★493.65：本批开关读取（读不到用 default）。"""
    try:
        import config as _c
        return bool(getattr(_c, name, default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.m49365_flag", level="debug")
        return default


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
    """★493.57 刀2（烛微 E25-E26）：基线改 replay p95 + live-only 分离。

    旧口径的两个坑：
      * 基线取「影子行 p95」，但影子行里混着 3 条 4s 启动探针 → 把全量 p95 拉到 843ms
        （非启动样本实际 47.6ms）；
      * 快路径样本要求 ≥5 条 = 流量硬指标，1% 下凑不满。
    新口径：
      * **基线** = `tmp/m49356_replay_eval.json` 的 `latency_p95_ms`（离线 replay，稳定可复现）；
      * **live-only** = 排除 `origin ∈ {synthetic,startup,startup_reinit,replay}` 与 `is_synthetic` 的行；
      * 比值 ≤1.2 → PASS；live-only <5 条 → 明确「样本不足」（不再用流量卡死判定）。
    """
    _rep = _read_json(os.path.join(_TMP, "m49356_replay_eval.json")) or {}
    _base = _rep.get("latency_p95_ms")
    if not isinstance(_base, (int, float)) or _base <= 0:
        return False, ("replay 基线缺失：先跑 tools/m49356_replay_eval.py"
                       "（产物 tmp/m49356_replay_eval.json 的 latency_p95_ms）")
    _shadow_p = os.path.join(_DATA, "monitor", "self_query_shadow.jsonl")
    _rows = _read_jsonl(_shadow_p)
    # ★493.58 刀3（烛微 E12-E14）：**严格** live——旧实现 `origin or "live"` 把
    #   origin=None 的 216 条（含 131 条 offline_local）兜底成 live，2.45× 是混合样本；
    #   严格口径只认 origin==live 且 source_path==cortex（真实线上链路）。
    _live = sorted(int(r["elapsed_ms"]) for r in _rows
                   if str(r.get("origin") or "") == "live"
                   and str(r.get("source_path") or "") == "cortex"
                   and not r.get("is_synthetic")
                   and isinstance(r.get("elapsed_ms"), (int, float)))
    _none_origin = sum(1 for r in _rows if not r.get("origin"))
    _offline = sum(1 for r in _rows if str(r.get("source_path") or "") == "offline_local")
    if len(_live) < 5:
        return False, (f"strict live 样本 {len(_live)} 条（需 ≥5）；"
                       f"origin=None {_none_origin} 条（不计）/ offline_local {_offline} 条（不计）；"
                       f"基线 replay p95={_base:.0f}ms；取数 {os.path.relpath(_shadow_p, _ROOT)}")
    _live_p95 = _p95(_live)
    _hist_ratio = _live_p95 / float(_base)
    # ★493.60 刀1（烛微 E29-E31）：历史 8.79× 是 11-14 旧代尾部，不再当**当前**阻塞；
    #   当前基准看 m49359_gate5_bench.json（当前代码重放 46.7ms≈1.05× 离线）。
    _bench = _read_json(os.path.join(_TMP, "m49359_gate5_bench.json")) or {}
    _verdict = str(_bench.get("verdict") or "")
    _now_p95 = _bench.get("replay_now_p95_ms")
    _now_ratio = _bench.get("ratio_now_vs_offline")
    _today = int(_bench.get("today_live_rows") or 0)
    _hist_txt = (f"历史 live p95={_live_p95:.0f}ms / replay {_base:.0f}ms"
                 f" = {_hist_ratio:.2f}×（{len(_live)} 条，11-14 旧代尾部，仅参考；"
                 f"origin=None {_none_origin} / offline_local {_offline} 不计）")
    _now_txt = (f"当前 replay p95={_now_p95}ms = {_now_ratio}× 离线（{_verdict}）"
                if _now_p95 is not None else "当前 bench 缺失（先跑 m49359_gate5_bench.py）")
    if _m49365_flag("M49365_D2_GATE5_NO_LIVE_HARD", True):
        # ★493.65 刀2（烛微 493.63 P1）：去 live 硬卡——当前 replay bench 达标即 PASS，
        #   today live 只展示不参与判据（小林裁决：真实流量只记录不卡硬指标）。
        _ok = bool(_verdict in ("historic_tail", "pass")
                   and isinstance(_now_ratio, (int, float)) and _now_ratio <= 1.2)
        _tail = ("" if _ok
                 else "；当前 replay bench 未达标（先跑 tools/m49359_gate5_bench.py）")
        _tail += f"；today live={_today}（仅记录，不卡）"
    else:
        _ok = bool(_verdict == "historic_tail" and _today >= 5)
        _tail = "" if _ok else f"；待当前 live 样本实测（today_live={_today}，需 ≥5）"
    return _ok, f"{_now_txt} | {_hist_txt}{_tail}"


# ── 6 稳定 ──
def _gate6_pid_alive(pid) -> bool:
    """★493.69 刀1：纯 stdlib 存活检查（**不依赖 psutil**）。

    为什么不用 psutil（星轨实测）：默认 `python`（3.13.18）没装 psutil，
    `import psutil` 抛 `ModuleNotFoundError` 被 except 吞掉 → `_alive=False`
    → gate6 把「依赖缺失」伪装成「进程已死」，比不守卫更糟。

    ★语义与 `tools/semantic/encoder_sidecar._pid_alive` **相反**：
      * 那边「判不了偏 True」（安全侧，绝不误杀父进程）；
      * 这边「**判不了偏 False**」（严格侧：gate6 只在**确定**活着时才判存活，
        否则宁可 UNAVAILABLE 也不假 PASS）。

    写法：`OpenProcess(0x1000)` 拿句柄 + `GetExitCodeProcess` 必须 == 259(STILL_ACTIVE)。
    只 OpenProcess 不看退出码会把「已退出但句柄未释放」的僵尸判成活。
    """
    try:
        _pid = int(pid)
    except (TypeError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.gate6.pid_alive.int", level="debug")
        return False
    if _pid <= 0:
        return False
    try:
        import ctypes
        _k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        _h = _k.OpenProcess(0x1000, False, _pid)  # QUERY_LIMITED_INFORMATION
        if not _h:
            return False
        try:
            _code = ctypes.c_ulong(0)
            if not _k.GetExitCodeProcess(_h, ctypes.byref(_code)):
                return False
            return _code.value == 259  # STILL_ACTIVE
        finally:
            _k.CloseHandle(_h)
    except (AttributeError, OSError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.gate6.pid_alive", level="debug")
        return False


def _gate6() -> tuple[bool, str]:
    _snap = _read_json(os.path.join(_DATA, "monitor", "health_snapshot.json")) or {}
    # ★493.68 刀1（烛微 493.67 P0）：**陈旧快照假 PASS** 守卫。
    #   旧实现只读 uptime/rss：进程已死、快照停在 3 小时前，只要 uptime 数字够大
    #   就照样判 PASS。这里先验「进程存活 + 快照新鲜（≤30s ≈ 3 拍心跳）+ proc_gen 可追溯」，
    #   任一不满足 → `UNAVAILABLE：`（**不是 FAIL**：无法判定 ≠ 稳定不达标）。
    _pid = _snap.get("pid")
    _proc_gen = _snap.get("proc_gen")
    _ts = _snap.get("timestamp")
    _alive = _gate6_pid_alive(_pid) if _pid is not None else False
    _fresh = False
    try:
        _fresh = (time.time() - float(_ts)) <= 30.0
    except (TypeError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_cutover_gate.gate6.fresh", level="debug")
        _fresh = False
    if not (_alive and _fresh and _proc_gen):
        return False, (f"UNAVAILABLE：pid={_pid} alive={_alive} "
                       f"proc_gen={_proc_gen!r} fresh={_fresh}"
                       f"（进程未存活/快照陈旧，不参与门禁判定）")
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
    # ★493.72 刀5（小林 2026-11-19 拍板「不用等七天持续稳定，该重启就重启」）：
    #   uptime **降级为记录项**，不再作为 FAIL 判据；只保留 rss 上界（<12GB）作为硬指标。
    #   注意：这不代表"稳定达标"，只是把「天数」从门槛里拿掉——报告里必须写清。
    _ok = bool(0 < _rss < 12 * 1024)
    _up_txt = (f"uptime={_up / 86400:.1f} 天（仅记录，不卡）"
               if _up else "uptime 未读到（仅记录，不卡）")
    _rss_txt = f"rss={_rss:.0f}MB（<12GB）" if _rss else "rss 未读到"
    if _ok:
        return True, f"{_up_txt}，{_rss_txt}{_hb_txt}"
    return False, f"{_up_txt}，{_rss_txt}（超 12GB 或未读到）{_hb_txt}"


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
    3: "data/monitor/eval_review_*.jsonl（带 answer_source + 时间的真实人工回填行）",
    4: "tmp/m49357_replay_quality.json（replay 真错<5%）+ config pct（live 仅记录）",
    5: "tmp/m49356_replay_eval.json（replay p95）+ shadow live-only（排除 startup/synthetic）",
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
        # ★493.68 刀1：三态——`UNAVAILABLE`（无法判定）与 `FAIL`（稳定不达标）分开，
        #   避免「进程已死 → 看起来像回归」的误读。UNAVAILABLE 不计 PASS。
        _status = ("unavailable" if str(_detail).startswith("UNAVAILABLE")
                   else ("pass" if _ok else "fail"))
        _res.append({"gate": _n, "name": _name, "passed": bool(_ok),
                     "status": _status, "detail": _detail,
                     "evidence": _EVIDENCE.get(_n, "")})
        print("[%d] %-7s %-16s %s" % (
            _n, {"pass": "PASS", "unavailable": "UNAVAIL", "fail": "FAIL"}[_status],
            _name, _detail))
        print("        证据: %s" % _EVIDENCE.get(_n, "-"))
    _ok_n = sum(1 for _r in _res if _r["passed"])
    _unav_n = sum(1 for _r in _res if _r.get("status") == "unavailable")
    _fail_n = sum(1 for _r in _res if _r.get("status") == "fail")
    print(f"\n[m49353] {_ok_n}/8 达标；未达标 {8 - _ok_n} 项"
          f"（含 {_unav_n} 项 UNAVAILABLE、{_fail_n} 项 FAIL）")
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
