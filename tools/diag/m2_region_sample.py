# -*- coding: utf-8 -*-
"""M2 大块内容采样器：对已探明的大块做多点采样 + 内容特征识别

承接 m2_region_probe.py：那边只读头部 256 字节做粗分类，这边对大块
在多个位置（头/1/4/中/3/4/尾）各读一段，做内容类型判定，回答
"这些 32MB 级别的块里到底装了什么"。

用法：
    python tools/diag/m2_region_sample.py --pid 45228 --min-mb 16 --chunk 4096
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import sys
import time

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400

MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
MEM_MAPPED = 0x40000

TYPE_NAME = {MEM_PRIVATE: "PRIVATE", MEM_MAPPED: "MAPPED"}


class MEMORY_BASIC_INFORMATION64(ctypes.Structure):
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


TEXT_RUN = re.compile(rb"[ -~\t\r\n]{16,}")


def classify(buf: bytes) -> tuple[str, str]:
    """返回 (类型, 证据摘要)。"""
    if not buf:
        return "empty", ""
    n = len(buf)
    zeros = buf.count(0)
    if zeros == n:
        return "all_zero", ""
    density = 1.0 - zeros / n

    # 已知魔数
    if buf.startswith(b"\x80\x04") or buf.startswith(b"\x80\x05"):
        return "pickle", buf[:16].hex()
    if buf.startswith(b"\x93NUMPY"):
        return "numpy", buf[:16].hex()
    if buf.startswith(b"PK\x03\x04"):
        return "zip", buf[:16].hex()
    if buf.startswith(b"\x1f\x8b"):
        return "gzip", buf[:16].hex()
    if buf.startswith(b"\x89PNG") or buf.startswith(b"\xff\xd8\xff"):
        return "image", buf[:16].hex()
    if buf.startswith(b"\x00asm"):
        return "wasm", buf[:16].hex()

    # JSON / 文本：抽取可读片段
    runs = [m.group(0) for m in TEXT_RUN.finditer(buf[:2048])]
    text_bytes = sum(len(r) for r in runs)
    if text_bytes > 96:
        sample = b" ".join(runs[:6]).decode("utf-8", "replace")[:240]
        is_json = sample.lstrip().startswith(("{", "[", '"')) and (":" in sample)
        # UTF-8 中文检测（多字节序列）
        cjk = any(0x4E00 <= ord(ch) <= 0x9FFF for ch in sample)
        kind = "json_text" if is_json else ("utf8_text_cjk" if cjk else "ascii_text")
        return kind, sample.replace("\n", "\\n")

    # 指针数组检测（x64 用户态地址）
    if n >= 32:
        slots = (n - 7) // 8
        ptr_like = 0
        for i in range(0, n - 7, 8):
            v = int.from_bytes(buf[i:i + 8], "little")
            if 0x10000 <= v <= 0x00007FFFFFFFFFFF:
                ptr_like += 1
        if slots and ptr_like / slots > 0.6:
            return "pointer_array", f"{ptr_like}/{slots}"

    if density < 0.1:
        return "sparse_binary", f"density={density:.2f}"
    return "binary", f"density={density:.2f} head={buf[:24].hex()}"


def main() -> int:
    ap = argparse.ArgumentParser(description="M2 大块内容采样器")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--min-mb", type=float, default=16.0)
    ap.add_argument("--chunk", type=int, default=4096)
    ap.add_argument("--out-dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "monitor", "memory"))
    args = ap.parse_args()

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wt.HANDLE
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                   ctypes.POINTER(MEMORY_BASIC_INFORMATION64), ctypes.c_size_t]
    k32.ReadProcessMemory.restype = wt.BOOL
    k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]

    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, args.pid)
    if not h:
        print(f"[FAIL] OpenProcess 失败 err={ctypes.get_last_error()}", file=sys.stderr)
        return 2

    # 遍历
    mbi = MEMORY_BASIC_INFORMATION64()
    addr, regions = 0, []
    while addr <= 0x00007FFFFFFFFFFF:
        if not k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            break
        if mbi.RegionSize == 0:
            break
        regions.append((int(mbi.BaseAddress), int(mbi.RegionSize),
                        int(mbi.State), int(mbi.Type), int(mbi.Protect)))
        nxt = int(mbi.BaseAddress) + int(mbi.RegionSize)
        if nxt <= addr:
            break
        addr = nxt

    min_bytes = int(args.min_mb * 1024 * 1024)
    big = [r for r in regions if r[2] == MEM_COMMIT and r[1] >= min_bytes
           and r[3] in (MEM_PRIVATE, MEM_MAPPED)]

    def rd(base: int, size: int) -> bytes | None:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(h, ctypes.c_void_p(base), buf, size, ctypes.byref(got))
        if not ok or not got.value:
            return None
        return bytes(buf.raw[:got.value])

    results = []
    for (base, size, state, mtype, protect) in big:
        pts = [0, size // 4, size // 2, (3 * size) // 4, max(0, size - args.chunk)]
        per = []
        cls_counter: dict[str, int] = {}
        for off in pts:
            buf = rd(base + off, args.chunk)
            if buf is None:
                per.append({"off": off, "cls": "read_failed", "ev": ""})
                continue
            c, ev = classify(buf)
            per.append({"off": off, "cls": c, "ev": ev})
            cls_counter[c] = cls_counter.get(c, 0) + 1
        # 主类 = 出现最多的非 all_zero 类；全 0 则 all_zero
        main_cls = max(cls_counter.items(), key=lambda kv: kv[1])[0] if cls_counter else "unknown"
        results.append({
            "base_hex": f"0x{base:x}",
            "size_mb": round(size / 1048576, 2),
            "type": TYPE_NAME.get(mtype, str(mtype)),
            "main_class": main_cls,
            "points": per,
        })

    k32.CloseHandle(h)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    os.makedirs(args.out_dir, exist_ok=True)
    jp = os.path.join(args.out_dir, f"m2_region_sample_{stamp}.json")
    tp = os.path.join(args.out_dir, f"m2_region_sample_{stamp}.txt")

    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"pid": args.pid, "stamp": stamp,
                   "big_count": len(results),
                   "big_total_mb": round(sum(r["size_mb"] for r in results), 1),
                   "items": results}, f, ensure_ascii=False, indent=2)

    # 汇总
    agg: dict[str, list] = {}
    for r in results:
        agg.setdefault(r["main_class"], [0, 0.0])
        agg[r["main_class"]][0] += 1
        agg[r["main_class"]][1] += r["size_mb"]

    lines = [f"M2 大块内容采样  pid={args.pid}  @ {stamp}", "=" * 78,
             f"大块数量 {len(results)}  合计 {round(sum(r['size_mb'] for r in results), 1)} MiB",
             "-" * 78,
             f"{'地址':<20}{'MB':>9}  {'主类':<16}证据"]
    for r in sorted(results, key=lambda x: -x["size_mb"]):
        ev = ""
        for p in r["points"]:
            if p["ev"]:
                ev = p["ev"]
                break
        lines.append(f"{r['base_hex']:<20}{r['size_mb']:>9.2f}  {r['main_class']:<16}{ev[:110]}")
    lines.append("-" * 78)
    lines.append("按主类聚合：")
    for c, (cnt, mb) in sorted(agg.items(), key=lambda kv: -kv[1][1]):
        lines.append(f"  {c:<18} {cnt:>4} 个  合计 {mb:>8.1f} MiB")

    with open(tp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n[OUT] {jp}")
    print(f"[OUT] {tp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
