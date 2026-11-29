# -*- coding: utf-8 -*-
"""M2 大块内存区归因探针（不依赖 PerfView/ETW 分析引擎）

用途：
    对目标进程（曈曈 PulseNet pid）用 VirtualQueryEx 遍历全部虚拟内存区，
    统计 MEM_PRIVATE / MEM_IMAGE / MEM_MAPPED 三类分布，并把 >= 阈值的大块
    逐个读头部若干字节做特征判定，输出 JSON + 人类可读摘要。

为什么不用 PerfView：
    本机 PerfView.exe 是 PERFVIEW_COLLECT 采集专用构建，不含分析引擎，
    "view" 子命令直接报 `view not a perfView command`，无法解析 ETL。

输出：
    data/monitor/memory/m2_region_probe_<timestamp>.json
    data/monitor/memory/m2_region_probe_<timestamp>.txt

用法：
    python tools/diag/m2_region_probe.py --pid 45228
    python tools/diag/m2_region_probe.py --pid 45228 --min-mb 16 --head-bytes 256
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400

MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_FREE = 0x10000
MEM_PRIVATE = 0x20000
MEM_MAPPED = 0x40000
MEM_IMAGE = 0x1000000

TYPE_NAME = {MEM_PRIVATE: "PRIVATE", MEM_MAPPED: "MAPPED", MEM_IMAGE: "IMAGE"}
STATE_NAME = {MEM_COMMIT: "COMMIT", MEM_RESERVE: "RESERVE", MEM_FREE: "FREE"}

# 常见页保护位（用于判断这块是只读/可读写/不可访问）
PROTECT_FLAGS = [
    (0x01, "NOACCESS"),
    (0x02, "R"),
    (0x04, "RW"),
    (0x08, "WC"),
    (0x10, "X"),
    (0x20, "RX"),
    (0x40, "RWX"),
    (0x80, "WCX"),
]


class MEMORY_BASIC_INFORMATION64(ctypes.Structure):
    """x64 MEMORY_BASIC_INFORMATION（sizeof == 48）。"""

    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wt.DWORD),
        ("PartitionId", wt.WORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


def _protect_str(p: int) -> str:
    names = [n for bit, n in PROTECT_FLAGS if p & bit]
    return "|".join(names) if names else f"0x{p:x}"


def _classify_head(buf: bytes) -> str:
    """对头部字节做粗分类，用于判断这块内存是"从没写过"还是"确实有数据"。"""
    if not buf:
        return "unreadable"
    n = len(buf)
    zeros = buf.count(0)
    if zeros == n:
        return "all_zero"
    if zeros / n > 0.9:
        return "mostly_zero"
    # 检测是否像指针数组（大量值落在用户态地址范围 0x10000 ~ 0x00007fff_ffffffff）
    ptr_like = 0
    if n >= 16:
        for i in range(0, n - 7, 8):
            v = int.from_bytes(buf[i:i + 8], "little")
            if 0x10000 <= v <= 0x00007FFFFFFFFFFF:
                ptr_like += 1
        slots = (n - 7) // 8
        if slots and ptr_like / slots > 0.6:
            return "pointer_array"
    # 检测 ASCII 文本
    printable = sum(1 for b in buf[:64] if 32 <= b < 127)
    if printable / min(64, n) > 0.85:
        return "ascii_text"
    return "mixed_data"


def _first_nonzero_offset(buf: bytes) -> int:
    for i, b in enumerate(buf):
        if b:
            return i
    return -1


def main() -> int:
    ap = argparse.ArgumentParser(description="M2 大块内存区归因探针")
    ap.add_argument("--pid", type=int, required=True, help="目标进程 pid")
    ap.add_argument("--min-mb", type=float, default=16.0, help="只详细采样 >= 该 MiB 的区")
    ap.add_argument("--head-bytes", type=int, default=256, help="每个大区读取头部字节数")
    ap.add_argument("--out-dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "monitor", "memory"))
    args = ap.parse_args()

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wt.HANDLE
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                   ctypes.POINTER(MEMORY_BASIC_INFORMATION64),
                                   ctypes.c_size_t]
    k32.ReadProcessMemory.restype = wt.BOOL
    k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.CloseHandle.argtypes = [wt.HANDLE]

    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, args.pid)
    if not h:
        print(f"[FAIL] OpenProcess(pid={args.pid}) 失败 err={ctypes.get_last_error()}", file=sys.stderr)
        return 2

    t0 = time.time()
    mbi = MEMORY_BASIC_INFORMATION64()
    addr = 0
    regions = []
    max_addr = 0x00007FFFFFFFFFFF

    while addr <= max_addr:
        ok = k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
        if not ok:
            break
        if mbi.RegionSize == 0:
            break
        regions.append({
            "base": int(mbi.BaseAddress),
            "alloc_base": int(mbi.AllocationBase),
            "size": int(mbi.RegionSize),
            "state": int(mbi.State),
            "protect": int(mbi.Protect),
            "type": int(mbi.Type),
        })
        nxt = int(mbi.BaseAddress) + int(mbi.RegionSize)
        if nxt <= addr:
            break
        addr = nxt

    print(f"[OK] 遍历完成：{len(regions)} 个区，耗时 {time.time() - t0:.2f}s")

    # 汇总
    total = sum(r["size"] for r in regions if r["state"] == MEM_COMMIT)
    by_type: dict[str, int] = {}
    by_type_committed: dict[str, int] = {}
    for r in regions:
        t = TYPE_NAME.get(r["type"], f"TYPE_{r['type']}")
        by_type[t] = by_type.get(t, 0) + r["size"]
        if r["state"] == MEM_COMMIT:
            by_type_committed[t] = by_type_committed.get(t, 0) + r["size"]

    # 大块筛选（只看已提交的私有/映射）
    min_bytes = int(args.min_mb * 1024 * 1024)
    big = [r for r in regions
           if r["state"] == MEM_COMMIT and r["size"] >= min_bytes
           and r["type"] in (MEM_PRIVATE, MEM_MAPPED)]

    # 逐块读头
    detailed = []
    read_fail = 0
    for r in big:
        buf = ctypes.create_string_buffer(args.head_bytes)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(h, ctypes.c_void_p(r["base"]), buf,
                                   args.head_bytes, ctypes.byref(got))
        head = None
        if ok and got.value:
            head = bytes(buf.raw[:got.value])
            cls = _classify_head(head)
            first_nz = _first_nonzero_offset(head)
        else:
            cls = "read_failed"
            first_nz = -1
            read_fail += 1
        detailed.append({
            "base_hex": f"0x{r['base']:x}",
            "size_mb": round(r["size"] / 1048576, 2),
            "type": TYPE_NAME.get(r["type"], r["type"]),
            "protect": _protect_str(r["protect"]),
            "head_class": cls,
            "first_nonzero_off": first_nz,
            "head_hex": (head[:64].hex() if head else ""),
        })

    k32.CloseHandle(h)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    os.makedirs(args.out_dir, exist_ok=True)
    jp = os.path.join(args.out_dir, f"m2_region_probe_{stamp}.json")
    tp = os.path.join(args.out_dir, f"m2_region_probe_{stamp}.txt")

    payload = {
        "pid": args.pid,
        "timestamp": stamp,
        "elapsed_sec": round(time.time() - t0, 2),
        "region_count": len(regions),
        "committed_mb": round(total / 1048576, 1),
        "by_type_total_mb": {k: round(v / 1048576, 1) for k, v in by_type.items()},
        "by_type_committed_mb": {k: round(v / 1048576, 1) for k, v in by_type_committed.items()},
        "big_threshold_mb": args.min_mb,
        "big_count": len(big),
        "big_total_mb": round(sum(r["size"] for r in big) / 1048576, 1),
        "big_read_failed": read_fail,
        "big_regions": detailed,
    }
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    lines = []
    lines.append(f"M2 大块内存区归因探针  pid={args.pid}  @ {stamp}")
    lines.append("=" * 72)
    lines.append(f"虚拟内存区总数           : {len(regions)}")
    lines.append(f"已提交合计               : {payload['committed_mb']} MiB")
    for k, v in payload["by_type_committed_mb"].items():
        lines.append(f"  已提交 {k:<8}        : {v} MiB")
    lines.append(f">= {args.min_mb} MiB 大块数量      : {len(big)} 个")
    lines.append(f">= {args.min_mb} MiB 大块合计      : {payload['big_total_mb']} MiB")
    lines.append(f"读取失败                 : {read_fail}")
    lines.append("-" * 72)
    lines.append(f"{'地址':<20}{'大小MB':>10}  {'类型':<8}{'保护':<8}{'头部特征':<16}首个非零")
    for d in detailed:
        lines.append(f"{d['base_hex']:<20}{d['size_mb']:>10.2f}  {d['type']:<8}"
                     f"{d['protect']:<8}{d['head_class']:<16}{d['first_nonzero_off']}")
    lines.append("-" * 72)
    # 按头部特征聚合
    agg: dict[str, tuple[int, float]] = {}
    for d in detailed:
        c = d["head_class"]
        cnt, mb = agg.get(c, (0, 0.0))
        agg[c] = (cnt + 1, mb + d["size_mb"])
    lines.append("按头部特征聚合：")
    for c, (cnt, mb) in sorted(agg.items(), key=lambda kv: -kv[1][1]):
        lines.append(f"  {c:<16} {cnt:>4} 个  合计 {mb:.1f} MiB")

    with open(tp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("\n".join(lines))
    print(f"\n[OUT] {jp}")
    print(f"[OUT] {tp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
