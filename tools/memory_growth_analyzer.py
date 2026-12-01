#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""内存增长排查分析器（只读，绝不写生产数据）—— 主线第65批 T5/P2。

用法（493.31 刀4 补齐任务书锚点命令）：
    python tools/memory_growth_analyzer.py snapshot --out snap1.jsonl
    python tools/memory_growth_analyzer.py snapshot --out snap2.jsonl
    python tools/memory_growth_analyzer.py compare_snapshots snap1.jsonl snap2.jsonl
    python tools/memory_growth_analyzer.py window --hours 2        # 真实 22h 时序滑窗
    python tools/memory_growth_analyzer.py [--top 20] [--report <out.json>]  # 旧用法

产出：进程 RSS/VMS、top 对象类型（按实例数量）、GC 统计，可选写出结构化报告。
安全：仅做 gc/sys 内省与 psutil 进程快照，不修改任何框架状态、不写生产 data/。

★493.31 刀4 前提核实：任务书给的 ``snapshot --out`` / ``compare_snapshots``
  子命令在本工具里**原本不存在**（原实现只有 --top/--report 及库函数
  compare_snapshots(dict,dict)），锚点命令直接跑会 argparse 报错。本批补齐 CLI，
  并新增 ``window`` 子命令读取活体自建的真实 RSS 时序
  ``data/monitor/memory_by_organ_YYYYMMDD.json``（约 256 点 / 5 分钟间隔 / 22h），
  做 2 小时滑窗实测 —— 否则「等 2 小时」在单批交付窗口内无法给出真实数字。
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc


def get_process_memory() -> dict:
    """当前进程内存占用（psutil 可用时；否则降级为 0）。"""
    _rss = _vms = _pct = 0.0
    try:
        import psutil
        _p = psutil.Process()
        _mi = _p.memory_info()
        _rss = _mi.rss / 1048576.0
        _vms = _mi.vms / 1048576.0
        _pct = _p.memory_percent()
    except Exception as e:
        silent_exc(e, where="tools.memory_growth_analyzer::get_process_memory L35", level="debug")
    return {"rss_mb": round(_rss, 1), "vms_mb": round(_vms, 1), "percent": round(_pct, 1)}


def analyze_top_object_types(limit: int = 20) -> list[dict]:
    """按实例数量统计 top 对象类型（排查内存增长来源，如缓存无限增长）。"""
    _cnt: dict[str, int] = {}
    for _o in gc.get_objects():
        _t = type(_o).__name__
        _cnt[_t] = _cnt.get(_t, 0) + 1
    _sorted = sorted(_cnt.items(), key=lambda kv: kv[1], reverse=True)
    return [{"type": k, "count": v} for k, v in _sorted[:limit]]


def build_report(limit: int = 20) -> dict:
    _gc_stats = []
    try:
        _gc_stats = [s.get("collections", 0) for s in gc.get_stats()]
    except Exception as _e179:
        silent_exc(_e179, where="tools/memory_growth_analyzer.py::build_report.67", level="debug")
        _gc_stats = []
    return {
        "generated_at": time.time(),
        "process_memory": get_process_memory(),
        "top_object_types": analyze_top_object_types(limit),
        "gc_collections": _gc_stats,
        "read_only": True,
    }


def compare_snapshots(prev: dict, cur: dict) -> dict:
    """★主线第66批 T1.1：对比两份 build_report() 快照，定位增长最快的对象类型。

    prev/cur 均为 build_report() 产出的 dict。返回：
      {rss_delta_mb, vms_delta_mb, delta_top_types:[{type, prev, cur, delta}...]}
    delta_top_types 按 delta 降序（增长最快在前），供定位内存泄漏模块。
    """
    _prev_map = {r["type"]: r["count"] for r in prev.get("top_object_types", [])}
    _cur_map = {r["type"]: r["count"] for r in cur.get("top_object_types", [])}
    _all = set(_prev_map) | set(_cur_map)
    _deltas = []
    for _t in _all:
        _p = _prev_map.get(_t, 0)
        _c = _cur_map.get(_t, 0)
        if _c != _p:
            _deltas.append({"type": _t, "prev": _p, "cur": _c, "delta": _c - _p})
    _deltas.sort(key=lambda d: d["delta"], reverse=True)
    _pm = prev.get("process_memory", {})
    _cm = cur.get("process_memory", {})
    return {
        "rss_delta_mb": round(_cm.get("rss_mb", 0.0) - _pm.get("rss_mb", 0.0), 1),
        "vms_delta_mb": round(_cm.get("vms_mb", 0.0) - _pm.get("vms_mb", 0.0), 1),
        "delta_top_types": _deltas,
    }


# ───────────────── 493.31 刀4：任务书锚点 CLI 补齐 ─────────────────
def live_rss_mb() -> dict:
    """读活体自建的 RSS 观测面（只读）。

    顺序：``data/monitor/health_snapshot.json`` 的 ``memory.process_rss_mb``
    优先（活体进程真实 RSS），退化到本进程 ``get_process_memory()``。
    本分析器是独立短命进程，自身 RSS 不能代表活体，故必须区分来源并如实标注。
    """
    _p = os.path.join("data", "monitor", "health_snapshot.json")
    if os.path.isfile(_p):
        try:
            _d = json.load(open(_p, encoding="utf-8"))
            _m = _d.get("memory") or {}
            _v = _m.get("process_rss_mb")
            if isinstance(_v, (int, float)) and _v > 0:
                return {"rss_mb": round(float(_v), 1),
                        "source": "health_snapshot.memory.process_rss_mb",
                        "growth_mb_per_min": _m.get("growth_mb_per_min"),
                        "steady_growth_mb_per_min": _m.get("steady_growth_mb_per_min"),
                        "uptime_sec": _m.get("uptime_sec")}
        except Exception as _e:
            silent_exc(_e, where="memory_growth_analyzer.live_rss_mb", level="debug")
    return {"rss_mb": get_process_memory()["rss_mb"],
            "source": "self_process_fallback"}


def make_snapshot(top: int = 20) -> dict:
    _rep = build_report(top)
    _live = live_rss_mb()
    return {
        "ts": time.time(),
        "generated_at": _rep.get("generated_at"),
        "rss_mb": _live["rss_mb"],
        "rss_source": _live["source"],
        "growth_mb_per_min": _live.get("growth_mb_per_min"),
        "steady_growth_mb_per_min": _live.get("steady_growth_mb_per_min"),
        "uptime_sec": _live.get("uptime_sec"),
        "self_process_memory": _rep.get("process_memory"),
        "top_object_types": _rep.get("top_object_types", []),
        "gc_collections": _rep.get("gc_collections", []),
    }


def _read_snapshot(path: str) -> dict:
    """读 snapshot 文件：jsonl 取最后一行，或单 json dict。"""
    with open(path, encoding="utf-8") as _f:
        _txt = _f.read().strip()
    if not _txt:
        return {}
    try:
        return json.loads(_txt)
    except Exception as _e:
        # 单行 json 解析失败 ⇒ 可能是 jsonl（多行快照），继续按行取最后一条
        silent_exc(_e, where="memory_growth_analyzer._read_snapshot.json",
                   level="debug")
    _rows = [json.loads(_l) for _l in _txt.splitlines() if _l.strip()]
    return _rows[-1] if _rows else {}


def compare_files(prev_path: str, cur_path: str) -> dict:
    _p, _c = _read_snapshot(prev_path), _read_snapshot(cur_path)
    # 库函数 compare_snapshots 读 process_memory.rss_mb；本批 snapshot 把活体
    # RSS 放在顶层 rss_mb（独立进程自身 RSS 另存 self_process_memory）。
    # 显式桥接，避免把「活体 RSS」误算成 0（自身进程 RSS 不参与对比）。
    _norm = lambda _s: {
        "process_memory": {"rss_mb": _s.get("rss_mb", 0.0),
                           "vms_mb": (_s.get("self_process_memory") or {}).get(
                               "vms_mb", 0.0)},
        "top_object_types": _s.get("top_object_types", []),
    }
    _d = compare_snapshots(_norm(_p), _norm(_c))
    _t0, _t1 = _p.get("ts", 0), _c.get("ts", 0)
    _span_h = round((_t1 - _t0) / 3600.0, 3) if _t1 > _t0 else None
    _d.update({
        "prev_path": prev_path, "cur_path": cur_path,
        "prev_ts": _t0, "cur_ts": _t1, "span_hours": _span_h,
        "prev_rss_mb": _p.get("rss_mb"), "cur_rss_mb": _c.get("rss_mb"),
        "rss_source": _c.get("rss_source") or _p.get("rss_source"),
        "threshold_mb": 500.0,
        "under_500mb": _d["rss_delta_mb"] < 500.0,
        "span_ge_2h": bool(_span_h is not None and _span_h >= 2.0),
    })
    return _d


def telemetry_windows(path: str = "", hours: float = 2.0) -> dict:
    """用活体真实 RSS 时序做 N 小时滑窗实测（不等待墙钟 2 小时）。

    数据源 ``data/monitor/memory_by_organ_YYYYMMDD.json`` 的 ``records[].rss_mb``
    是活体进程 RSS（256 点 / 300s 间隔 / 22h）。返回全窗口里的最坏/最近/平均
    增幅与对应时段，供「<500MB 已压住 / >500MB 定位持有者」判定。
    """
    _p = path or os.path.join(
        "data", "monitor", "memory_by_organ_%s.json" % time.strftime("%Y%m%d"))
    if not os.path.isfile(_p):
        return {"error": "telemetry_not_found", "path": _p}
    _d = json.load(open(_p, encoding="utf-8"))
    _rs = [(r["ts"], r["rss_mb"]) for r in _d.get("records", [])
           if isinstance(r.get("rss_mb"), (int, float)) and r.get("ts")]
    _rs.sort()
    if len(_rs) < 2:
        return {"error": "insufficient_samples", "samples": len(_rs)}
    _span = hours * 3600.0
    _w = []
    for _i, (_t0, _v0) in enumerate(_rs):
        _j = _i
        while _j + 1 < len(_rs) and _rs[_j + 1][0] - _t0 <= _span:
            _j += 1
        if _j > _i:
            _w.append({"from": _rs[_i][0], "to": _rs[_j][0],
                       "from_rss": _rs[_i][1], "to_rss": _rs[_j][1],
                       "delta_mb": round(_rs[_j][1] - _rs[_i][1], 1),
                       "span_hours": round((_rs[_j][0] - _t0) / 3600.0, 3)})
    if not _w:
        return {"error": "no_full_window", "samples": len(_rs)}
    _full = [x for x in _w if x["span_hours"] >= hours * 0.9]
    _pool = _full or _w
    _worst = max(_pool, key=lambda x: x["delta_mb"])
    _last = _pool[-1]
    _fmt = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    for _x in (_worst, _last):
        _x["from_str"] = _fmt(_x["from"])
        _x["to_str"] = _fmt(_x["to"])
    return {
        "path": _p, "samples": len(_rs), "hours": hours,
        "first": _fmt(_rs[0][0]), "last": _fmt(_rs[-1][0]),
        "total_span_hours": round((_rs[-1][0] - _rs[0][0]) / 3600.0, 2),
        "windows": len(_pool),
        "latest_window": _last, "worst_window": _worst,
        "mean_delta_mb": round(sum(x["delta_mb"] for x in _pool) / len(_pool), 1),
        "n_over_500mb": sum(1 for x in _pool if x["delta_mb"] >= 500.0),
        "verdict": ("under_500mb" if _worst["delta_mb"] < 500.0
                    else "over_500mb_need_holder_attribution"),
    }


def holder_attribution(proc_gen: str = "", date_str: str = "") -> dict:
    """493.31 刀4 / 493.32 刀3 修正：2h 增幅 >500MB 时的持有者归因（只读）。

    ★493.32 前提纠正：493.31 的 ``native_or_untracked_allocation_dominates``
    **是测量伪影，不能据此下 native 结论**。``top20`` 来自
    ``PulseMetricsCollector.py:1720`` 的 ``gc.get_objects()``（只含 GC 跟踪的
    容器）+ ``sys.getsizeof`` 浅尺寸（:1724），按 count 取前 20 且 2s 预算截断；
    ``str``/``bytes``/``ndarray`` 与 dict 值里的大字符串**全部不可见**。
    ``heap_mb = max(0, RSS - image_mb)``（:2406），Windows ``memory_maps()``
    只暴露模块镜像（~168MB）⇒ heap_mb ≈ RSS。把 RSS 增量与浅口径容器字节相减，
    量纲不对等；实测 −72.63MB 正是 ``list`` 跌出 top20 造成的截断假象。

    故本函数现在只报告「GC 浅口径可见增量 / RSS 增量 / 覆盖率」，并把判词改为
    ``unmeasured_by_gc_shallow_probe``；要定位真实分配请跑
    ``tools/m49332_native_probe.py``（tracemalloc + pyarrow native replay）。
    """
    import glob
    _day = date_str or time.strftime("%Y%m%d")
    _ps = sorted(glob.glob(os.path.join("data", "reports", "memory",
                                        "top_types_%s_*.json" % _day)))
    _snaps = []
    for _p in _ps:
        try:
            _d = json.load(open(_p, encoding="utf-8"))
        except Exception as _e:
            silent_exc(_e, where="memory_growth_analyzer.holder_attribution.read",
                       level="debug")
            continue
        if proc_gen and _d.get("proc_gen") != proc_gen:
            continue
        _snaps.append((os.path.basename(_p), _d))
    if not proc_gen and _snaps:
        _gen = _snaps[-1][1].get("proc_gen")
        _snaps = [x for x in _snaps if x[1].get("proc_gen") == _gen]
    if len(_snaps) < 2:
        return {"error": "insufficient_snapshots", "count": len(_snaps)}
    (_, _a), (_, _b) = _snaps[0], _snaps[-1]
    _m0 = {r["type"]: r for r in _a.get("top20", [])}
    _m1 = {r["type"]: r for r in _b.get("top20", [])}
    _deltas = sorted(
        ({"type": t,
          "count_delta": _m1.get(t, {}).get("count", 0) - _m0.get(t, {}).get("count", 0),
          "bytes_delta_mb": round(
              (_m1.get(t, {}).get("bytes", 0) - _m0.get(t, {}).get("bytes", 0)) / 1048576.0, 2)}
         for t in set(_m0) | set(_m1)),
        key=lambda x: -x["count_delta"])
    _heap_delta = round((_b.get("heap_mb") or 0) - (_a.get("heap_mb") or 0), 1)
    _gc_bytes_delta = round(sum(x["bytes_delta_mb"] for x in _deltas), 2)
    return {
        "proc_gen": _b.get("proc_gen"),
        "snapshots": len(_snaps), "from": _snaps[0][0], "to": _snaps[-1][0],
        "heap_mb_from": _a.get("heap_mb"), "heap_mb_to": _b.get("heap_mb"),
        "heap_delta_mb": _heap_delta,
        "gc_visible_bytes_delta_mb": _gc_bytes_delta,
        "untracked_share_pct": round(
            100.0 * (1 - _gc_bytes_delta / _heap_delta), 1) if _heap_delta > 0 else None,
        "top_growing_types": _deltas[:8],
        # 493.32：不再把「GC 浅口径看不见」误判成「native 分配」。
        "measurement_scope": {
            "top20_source": "gc.get_objects() + sys.getsizeof (shallow, count-top20, 2s truncated)",
            "invisible_to_probe": ["str", "bytes", "int", "float", "numpy.ndarray",
                                   "dict/list VALUES", "pyarrow/native buffers"],
            "heap_mb_definition": "max(0, RSS - image_mb); on Windows image_mb≈168MB ⇒ heap≈RSS",
            "tracemalloc_mode": _b.get("tracemalloc_rows_state", "unknown"),
            "valid_inference": "仅可说明『GC 浅口径未测到』，不能说明『native 分配主导』",
        },
        "verdict": ("unmeasured_by_gc_shallow_probe"
                    if _heap_delta > 500 and abs(_gc_bytes_delta) < _heap_delta * 0.2
                    else "gc_shallow_visible_object_growth"),
        "next_step": ("python tools/m49332_native_probe.py --nodes 5536"
                      "  # tracemalloc + pyarrow native 真实分配调用点"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="内存增长排查分析器（只读）")
    _sub = _ap.add_subparsers(dest="cmd")
    _sp = _sub.add_parser("snapshot", help="采一份快照（jsonl 追加一行）")
    _sp.add_argument("--out", required=True)
    _sp.add_argument("--top", type=int, default=20)
    _cp = _sub.add_parser("compare_snapshots", help="对比两份快照")
    _cp.add_argument("prev")
    _cp.add_argument("cur")
    _wp = _sub.add_parser("window", help="真实 RSS 时序的 N 小时滑窗实测")
    _wp.add_argument("--hours", type=float, default=2.0)
    _wp.add_argument("--telemetry", default="")
    _hp = _sub.add_parser("holders", help="2h 增幅>500MB 时的持有者归因")
    _hp.add_argument("--proc-gen", default="")
    _hp.add_argument("--date", default="")
    # 493.31 之前旧用法：--top/--report（保留兼容，避免既有调用方断裂）
    _ap.add_argument("--top", type=int, default=20)
    _ap.add_argument("--report", default="")
    _ns = _ap.parse_args()
    if _ns.cmd == "snapshot":
        _snap = make_snapshot(_ns.top)
        _d = os.path.dirname(os.path.abspath(_ns.out))
        if _d and not os.path.isdir(_d):
            os.makedirs(_d, exist_ok=True)
        with open(_ns.out, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_snap, ensure_ascii=False) + "\n")
        print(f"快照 → {_ns.out}: RSS={_snap['rss_mb']:.1f}MB "
              f"来源={_snap['rss_source']}")
        return 0
    if _ns.cmd == "compare_snapshots":
        print(json.dumps(compare_files(_ns.prev, _ns.cur),
                         ensure_ascii=False, indent=2))
        return 0
    if _ns.cmd == "window":
        print(json.dumps(telemetry_windows(_ns.telemetry, _ns.hours),
                         ensure_ascii=False, indent=2))
        return 0
    if _ns.cmd == "holders":
        print(json.dumps(holder_attribution(_ns.proc_gen, _ns.date),
                         ensure_ascii=False, indent=2))
        return 0
    _rep = build_report(_ns.top)
    print(f"进程内存: RSS={_rep['process_memory']['rss_mb']:.1f}MB VMS={_rep['process_memory']['vms_mb']:.1f}MB 占比={_rep['process_memory']['percent']:.1f}%")
    print(f"Top {_ns.top} 对象类型:")
    for _r in _rep["top_object_types"]:
        print(f"  {_r['type']:<30} {_r['count']}")
    if _ns.report:
        _d = os.path.dirname(os.path.abspath(_ns.report))
        if _d and not os.path.isdir(_d):
            os.makedirs(_d, exist_ok=True)
        with open(_ns.report, "w", encoding="utf-8") as _f:
            _f.write(json.dumps(_rep, ensure_ascii=False, indent=2))
        print("报告已写出 →", _ns.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
