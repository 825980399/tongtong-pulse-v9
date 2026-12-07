#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D-229-1 外部轻采样：按间隔读取目标进程 RSS/VMS/线程/句柄/CPU，追加 JSONL。

用法：
  python tools/xingrui/mem_light_229.py --pid 44296 --interval 60 \
      --out data/monitor/mem_light_229.jsonl

约束：
  - 只读 psutil；缺失时降级 tasklist（RSS，其余字段为 null）。
  - 不 import nucleus/organs/functions，不写 data/knowledge。
  - 进程不存在 → WARNING 一行后退出 0；任何异常不抛栈。
  - --once 只采一次（供单测/人工抽查）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _warn(msg: str) -> None:
    sys.stderr.write(f"[mem_light_229][WARNING] {msg}\n")
    sys.stderr.flush()


def _tasklist_rss(pid: int):
    """tasklist 兜底：只解析 RSS（字节）；失败返回 None。"""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            text=True, encoding="mbcs", errors="ignore", timeout=10)
    except Exception as _e:
        _warn(f"tasklist 调用失败 pid={pid}: {type(_e).__name__}")
        return None
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("信息"):
            continue
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 5 and parts[1] == str(pid):
            mem = parts[-1].replace("K", "").replace(",", "").strip()
            try:
                return int(float(mem)) * 1024
            except Exception as _e:
                _warn(f"tasklist 内存解析失败 pid={pid}: {type(_e).__name__}")
                return None
    return None


def _sample(pid: int):
    """返回一条采样 dict；进程不存在/不可读返回 None。"""
    try:
        import psutil
    except Exception as _e_imp:
        _warn(f"psutil 不可用，降级 tasklist: {type(_e_imp).__name__}")
        psutil = None
    if psutil is not None:
        try:
            p = psutil.Process(pid)
            with p.oneshot():
                mi = p.memory_info()
                return {
                    "rss": int(mi.rss),
                    "vms": int(mi.vms),
                    "threads": int(p.num_threads()),
                    "handles": (int(p.num_handles())
                                if hasattr(p, "num_handles") else None),
                    "cpu_percent": float(p.cpu_percent(interval=None)),
                    "source": "psutil",
                }
        except Exception as _e_ps:
            _warn(f"psutil 采样失败 pid={pid}: {type(_e_ps).__name__}")
            return None
    rss = _tasklist_rss(pid)
    if rss is None:
        return None
    return {"rss": rss, "vms": None, "threads": None, "handles": None,
            "cpu_percent": None, "source": "tasklist"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="D-229-1 外部轻采样")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--out", default=os.path.join(
        ROOT, "data", "monitor", "mem_light_229.jsonl"))
    ap.add_argument("--once", action="store_true", help="只采一次后退出")
    args = ap.parse_args(argv)

    try:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    except Exception as _e_mk:
        _warn(f"创建输出目录失败: {type(_e_mk).__name__}")
        return 0

    while True:
        rec = _sample(args.pid)
        if rec is None:
            _warn(f"进程不存在或不可读 pid={args.pid}，退出")
            return 0
        rec = {"ts": datetime.now().isoformat(timespec="seconds"),
               "pid": args.pid, **rec}
        try:
            with open(args.out, "a", encoding="utf-8") as _f:
                _f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                _f.flush()
        except Exception as _e_w:
            _warn(f"写采样文件失败: {type(_e_w).__name__}")
            return 0
        if args.once:
            return 0
        try:
            time.sleep(max(1.0, float(args.interval)))
        except KeyboardInterrupt:
            _warn("收到 KeyboardInterrupt，退出")
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as _e_top:
        _warn(f"未预期异常: {type(_e_top).__name__}")
        sys.exit(0)
