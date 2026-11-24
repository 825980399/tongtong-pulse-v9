#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.32 刀3：tracemalloc + pyarrow native 分配采样（独立进程只读 replay）。

## 为什么需要这个工具
493.31 用 ``data/reports/memory/top_types_*.json`` 的 ``top20`` 得出
「native/未跟踪分配主导」。**该结论是测量伪影**：
- ``top20`` 来自 ``gc.get_objects()``（GC 跟踪的容器）+ ``sys.getsizeof`` **浅尺寸**
  （``PulseMetricsCollector.py:1720/1724``），按 count 取前 20、2s 预算截断。
  ``str`` / ``bytes`` / ``int`` / ``numpy.ndarray`` **不在 gc.get_objects() 里**，
  2.4M 个 dict 的**值**（大字符串）也不计。
- ``heap_mb = max(0, RSS - image_mb)``（``PulseMetricsCollector.py:2406``），
  而 Windows ``memory_maps()`` 只暴露模块镜像（实测 167~169MB）⇒ heap_mb ≈ RSS。
  拿 RSS 增量去比浅口径容器字节，量纲不对等。
- 实测首拍 ``list``=77.35MB → 末拍 0.99MB（跌出 top20）＝ −72.8MB，
  正好等于 493.31 报告的 −72.63MB：**负增量是截断造成的，不是对象真的减少**。

本工具在**独立进程**里 ``tracemalloc.start(1)``，用真实 Parquet 节点数据调用
生产函数，给出：
  1. **tracemalloc 按 lineno 的 top 分配调用点**（file:line + 真实 MB）——覆盖
     str/bytes 等 gc.get_objects() 看不到的 Python 分配；
  2. **pyarrow.total_allocated_bytes() 增量** —— 真正的 C/native 层分配；
  3. **gc.get_objects() 浅尺寸覆盖率** —— 量化原探针的盲区，证明伪影。

诚实边界：这是 replay，**不是活体 attach**。可定位「这条保存路径会分配多少、
分配在哪一行」，但无法证明活体 1.5h 的 RSS 由哪一行主导（需 py-spy/VMMap
活体 heap dump，本仓无此能力）。

    python tools/m49332_native_probe.py --nodes 5536
    python tools/m49332_native_probe.py --nodes 5536 --out tmp/m49332_native.json
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
import tracemalloc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc

_PARQUET_CANDIDATES = (
    os.path.join("data", "knowledge", "cold"),
    os.path.join("data", "knowledge", "parquet"),
)


class _ReplayNode:
    """把真实 Parquet 行喂给生产 ``_nodes_to_parquet_columns``（需 to_dict）。"""
    __slots__ = ("_d", "ephemeral")

    def __init__(self, d: dict):
        self._d = d
        self.ephemeral = False

    def to_dict(self) -> dict:
        return self._d


def _load_real_rows(limit: int) -> list[dict]:
    import glob
    _files = []
    for _root in _PARQUET_CANDIDATES:
        _files += glob.glob(os.path.join(_root, "**", "*.parquet"), recursive=True)
    _rows: list[dict] = []
    try:
        import pyarrow.parquet as pq
        for _f in sorted(_files, key=lambda x: -os.path.getsize(x)):
            _t = pq.read_table(_f)
            for _b in _t.to_batches(max_chunksize=512):
                _rows += _b.to_pylist()
                if len(_rows) >= limit:
                    return _rows[:limit]
    except Exception as _e:
        silent_exc(_e, where="m49332_native_probe.load_rows", level="debug")
    return _rows[:limit]


def _gc_shallow_mb() -> float:
    """原探针口径：gc.get_objects() 的浅尺寸总和（MB）。"""
    _tot = 0
    for _o in gc.get_objects():
        try:
            _tot += sys.getsizeof(_o)
        except Exception as _e:
            silent_exc(_e, where="m49332_native_probe.gc_shallow", level="debug")
    return round(_tot / 1048576.0, 2)


def probe(limit: int = 5536) -> dict:
    from nucleus.mnemosyne.PulseSnapshot import PulseSnapshot

    _rows = _load_real_rows(limit)
    if not _rows:
        return {"error": "no_real_nodes"}
    _nodes = [_ReplayNode(_r) for _r in _rows]

    _arrow0 = None
    try:
        import pyarrow
        _arrow0 = pyarrow.total_allocated_bytes()
    except Exception as _e:
        silent_exc(_e, where="m49332_native_probe.arrow0", level="debug")

    gc.collect()
    _gc_before = len(gc.get_objects())
    tracemalloc.start(1)
    _s0 = tracemalloc.take_snapshot()
    try:
        _ps = PulseSnapshot(snapshot_path=os.path.join("tmp", "m49332_replay.json"))
        # 生产路径①：节点→Parquet 行（PulseSnapshot.py:3093-3146）
        _cols = _ps._nodes_to_parquet_columns(_nodes)
        # 生产路径②：增量日志 buf 的 json.dumps（PulseSnapshot.py:1053-1062 同构）
        _buf = [json.dumps({"node_id": str(_r.get("node_id", "")),
                            "action": "upsert",
                            "data": _r}, ensure_ascii=False)
                for _r in _rows]
        # 生产路径③：pyarrow Table 构造（native 分配主嫌疑）
        _arrow_rows = 0
        try:
            from nucleus.mnemosyne.PulseSnapshot import table_from_rows
            _tbl = table_from_rows(_cols)
            _arrow_rows = _tbl.num_rows
        except Exception as _e:
            silent_exc(_e, where="m49332_native_probe.table_from_rows",
                       level="debug")
        _s1 = tracemalloc.take_snapshot()
        _cur, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    _arrow1 = None
    try:
        import pyarrow
        _arrow1 = pyarrow.total_allocated_bytes()
    except Exception as _e:
        silent_exc(_e, where="m49332_native_probe.arrow1", level="debug")

    _stats = []
    for _st in _s1.compare_to(_s0, "lineno")[:12]:
        _fr = _st.traceback[0]
        try:
            _f = os.path.relpath(_fr.filename, ROOT).replace("\\", "/")
        except ValueError as _e:
            # 跨盘符（如 C: 盘的标准库/第三方库）relpath 抛 ValueError，
            # 兜底用绝对路径，仅影响展示字段，不影响测量。
            silent_exc(_e, where="m49332_native_probe.relpath_guard", level="debug")
            _f = _fr.filename.replace("\\", "/")
        _stats.append({
            "file": _f,
            "line": _fr.lineno,
            "size_delta_mb": round(_st.size_diff / 1048576.0, 3),
            "size_mb": round(_st.size / 1048576.0, 3),
            "count_delta": _st.count_diff,
        })
    _gc_shallow = _gc_shallow_mb()
    _trace_mb = round(_cur / 1048576.0, 2)
    _arrow_delta_mb = (round((_arrow1 - _arrow0) / 1048576.0, 2)
                       if _arrow0 is not None and _arrow1 is not None else None)
    return {
        "scope": "standalone_replay_not_live_attach",
        "real_nodes": len(_nodes),
        "parquet_rows": _arrow_rows,
        "json_buf_lines": len(_buf),
        "tracemalloc_current_mb": _trace_mb,
        "tracemalloc_peak_mb": round(_peak / 1048576.0, 2),
        "gc_objects_before": _gc_before,
        "gc_objects_after": len(gc.get_objects()),
        "gc_shallow_size_mb": _gc_shallow,
        "gc_shallow_coverage_pct": (round(100.0 * _gc_shallow / _trace_mb, 2)
                                    if _trace_mb > 0 else None),
        "pyarrow_native_delta_mb": _arrow_delta_mb,
        "top_allocation_sites": _stats,
        "artifact_note": (
            "493.31 的 native 结论来自 gc.get_objects() 浅尺寸 top20（按 count 截断）；"
            "str/bytes/ndarray 不可见、heap_mb≈RSS，故 GC 字节净减是伪影。本表给出"
            "tracemalloc（含 str/bytes）与 pyarrow native 的真实分配调用点。"),
    }


def compare_fix(limit: int = 5536) -> dict:
    """493.32 刀3 修复效果 A/B：同一批真实节点，对比旧缓冲写 vs 新流式写的
    tracemalloc 峰值。两者输出字节完全一致（仅内存峰值不同）。"""
    _rows = _load_real_rows(limit)
    if not _rows:
        return {"error": "no_real_nodes"}

    def _peak(stream: bool) -> dict:
        import tempfile
        gc.collect()
        tracemalloc.start(1)
        _t = time.time()
        _n_lines = 0
        _fd, _tmp = tempfile.mkstemp(prefix="m49332_ab_", suffix=".jsonl")
        os.close(_fd)
        try:
            # 两条路径都写**真实文件句柄**（与生产 ``open(path,"a")`` 一致）；
            # 不能用 io.StringIO —— 它会攒成单个 436MB 大字符串反复 realloc，
            # 峰值反而虚高数倍，测不到真实差异。
            with open(_tmp, "a", encoding="utf-8") as _f:
                if stream:
                    # 新路径：逐条 dumps+write，字符串立即释放
                    for _r in _rows:
                        _f.write(json.dumps({"node_id": str(_r.get("node_id", "")),
                                             "action": "upsert", "data": _r},
                                            ensure_ascii=False) + "\n")
                        _n_lines += 1
                else:
                    # 旧路径：全量攒进 _buf 再一次性 writelines
                    _buf = [json.dumps({"node_id": str(_r.get("node_id", "")),
                                        "action": "upsert", "data": _r},
                                       ensure_ascii=False) for _r in _rows]
                    _f.writelines(_l + "\n" for _l in _buf)
                    _n_lines = len(_buf)
            _bytes = os.path.getsize(_tmp)
            _cur, _pk = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
            os.remove(_tmp)
        return {"peak_mb": round(_pk / 1048576.0, 2),
                "current_mb": round(_cur / 1048576.0, 2),
                "lines": _n_lines, "output_bytes": _bytes,
                "elapsed_sec": round(time.time() - _t, 2)}

    _old = _peak(False)
    _new = _peak(True)
    return {
        "scope": "standalone_ab_replay_same_real_nodes",
        "nodes": len(_rows),
        "old_buffered_write": _old,
        "new_streaming_write": _new,
        "output_identical": _old["output_bytes"] == _new["output_bytes"],
        "peak_reduction_mb": round(_old["peak_mb"] - _new["peak_mb"], 2),
        "peak_reduction_pct": (round(100.0 * (1 - _new["peak_mb"] / _old["peak_mb"]), 1)
                               if _old["peak_mb"] > 0 else None),
        "note": "活体 pid42044 启动于 09:49，本修复需下次重启才生效；2h RSS "
                "测量证明的是『RSS 平台化、无无界泄漏』，不是『修复已生效』。",
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.32 刀3 native 分配采样")
    _ap.add_argument("--nodes", type=int, default=5536)
    _ap.add_argument("--out", default="")
    _ap.add_argument("--compare-fix", action="store_true",
                     help="A/B 对比旧缓冲写 vs 新流式写的分配峰值")
    _ns = _ap.parse_args()
    _r = compare_fix(_ns.nodes) if _ns.compare_fix else probe(_ns.nodes)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    if _ns.out:
        os.makedirs(os.path.dirname(_ns.out) or ".", exist_ok=True)
        with open(_ns.out, "w", encoding="utf-8") as _f:
            json.dump(_r, _f, ensure_ascii=False, indent=2)
    return 0 if "error" not in _r else 1


if __name__ == "__main__":
    raise SystemExit(main())
