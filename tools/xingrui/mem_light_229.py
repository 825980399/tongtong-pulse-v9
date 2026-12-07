#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D-229-1 / 493.245 外部轻采样 v2：跟随主进程 + 断档标记 + 滑窗摘要 + 轮转。

用法：
  python tools/xingrui/mem_light_229.py --pid 10192 --interval 60 \
      --out data/monitor/mem_light_229.jsonl
  python tools/xingrui/mem_light_229.py --follow --interval 60 \
      --out data/monitor/mem_light_229.jsonl

约束：
  - --pid 与 --follow 互斥；--pid 仍为原有运维脚本保持兼容（未变必填语义）。
  - 只读 psutil；缺失时降级 tasklist（RSS，其余字段为 null）。
  - 不 import nucleus/organs/functions，不写 data/knowledge。
  - 进程不存在 → WARNING 一行后退出 0（--follow 无候选时等待下一拍）。
  - 任何异常不抛栈；--once 只采一次（供单测/人工抽查）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import deque
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_OUT = os.path.join(ROOT, "data", "monitor", "mem_light_229.jsonl")
MAX_BYTES = 20 * 1024 * 1024


def warn(msg: str) -> None:
    sys.stderr.write(f"[mem_light_229][WARNING] {msg}\n")
    sys.stderr.flush()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _tasklist_rss(pid: int):
    """tasklist 兜底：只解析 RSS（字节）；失败返回 None。"""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            text=True, encoding="mbcs", errors="ignore", timeout=10)
    except Exception as _e:
        warn(f"tasklist 调用失败 pid={pid}: {type(_e).__name__}")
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
                warn(f"tasklist 内存解析失败 pid={pid}: {type(_e).__name__}")
                return None
    return None


def _sample(pid: int):
    """返回一条采样 dict；进程不存在/不可读返回 None。"""
    try:
        import psutil
    except Exception as _e_imp:
        warn(f"psutil 不可用，降级 tasklist: {type(_e_imp).__name__}")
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
            warn(f"psutil 采样失败 pid={pid}: {type(_e_ps).__name__}")
            return None
    rss = _tasklist_rss(pid)
    if rss is None:
        return None
    return {"rss": rss, "vms": None, "threads": None, "handles": None,
            "cpu_percent": None, "source": "tasklist"}


def _resolve_main_pid(procs=None):
    """解析当前 pulse 主进程：python* + cmdline 含 main.py + cwd=项目根；取最新。"""
    if procs is None:
        try:
            import psutil
        except Exception as _e:
            warn(f"psutil 不可用，无法 follow: {type(_e).__name__}")
            return None
        procs = []
        try:
            for p in psutil.process_iter(["pid", "name", "cmdline", "cwd", "create_time"]):
                try:
                    procs.append(dict(p.info))
                except Exception as _e:
                    warn(f"进程信息读取失败 pid={p.get('pid')}: {type(_e).__name__}")
                    continue
        except Exception as _e:
            warn(f"进程枚举失败: {type(_e).__name__}")
            return None
    _root = os.path.normcase(os.path.abspath(ROOT))
    _cands = []
    for p in procs:
        try:
            _name = str(p.get("name") or "").lower()
            _cmd = p.get("cmdline") or []
            _cwd = str(p.get("cwd") or "")
            if not _name.startswith("python"):
                continue
            if not any("main.py" in str(c) for c in _cmd):
                continue
            if os.path.normcase(os.path.abspath(_cwd)) != _root:
                continue
            _cands.append((float(p.get("create_time") or 0), int(p.get("pid") or 0)))
        except Exception as _e:
            warn(f"候选进程解析失败 pid={p.get('pid')}: {type(_e).__name__}")
            continue
    if not _cands:
        return None
    return max(_cands)[1]


def _gap_seconds(now_ts: float, last_ts: float) -> float:
    return max(0.0, float(now_ts) - float(last_ts))


def _should_gap(now_ts: float, last_ts: float, interval: float) -> bool:
    if last_ts is None:
        return False
    return _gap_seconds(now_ts, last_ts) > max(3.0 * float(interval), 180.0)


def _slope_mb_per_min(points) -> float:
    """最小二乘斜率（MB/min）；与 364 `_slope_mb_per_min` 同口径。"""
    _pts = [(float(x), float(y)) for x, y in points if y is not None and float(y) > 0]
    if len(_pts) < 2:
        return 0.0
    _n = float(len(_pts))
    _mx = sum(p[0] for p in _pts) / _n
    _my = sum(p[1] for p in _pts) / _n
    _num = sum((x - _mx) * (y - _my) for x, y in _pts)
    _den = sum((x - _mx) ** 2 for x, _ in _pts)
    if _den <= 0:
        return 0.0
    return round((_num / _den) * 60.0, 2)


def _summary(window) -> dict:
    _vals = [float(v) for _, v in window if v is not None]
    if not _vals:
        return {"event": "summary", "n": 0}
    _s = sorted(_vals)
    _mid = len(_s) // 2
    _p50 = _s[_mid] if len(_s) % 2 else (_s[_mid - 1] + _s[_mid]) / 2.0
    return {"event": "summary", "n": len(_vals),
            "rss_min": round(min(_s), 1), "rss_max": round(max(_s), 1),
            "rss_p50": round(_p50, 1),
            "slope_mb_per_min": _slope_mb_per_min(window)}


def _rotate_if_needed(path: str, max_bytes: int = MAX_BYTES) -> bool:
    """超阈值则改名为 <out>.1（只留 1 个历史）并重开空文件。"""
    try:
        if not os.path.exists(path) or os.path.getsize(path) <= int(max_bytes):
            return False
        os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8"):
            pass
        return True
    except Exception as _e:
        warn(f"轮转失败: {type(_e).__name__}")
        return False


def _append(path: str, rec: dict) -> bool:
    _rotate_if_needed(path)
    try:
        with open(path, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            _f.flush()
        return True
    except Exception as _e:
        warn(f"写采样文件失败: {type(_e).__name__}")
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="D-229-1 / 493.245 外部轻采样")
    ap.add_argument("--pid", type=int, default=None, help="固定 pid（与 --follow 互斥）")
    ap.add_argument("--follow", action="store_true", help="跟随当前 pulse 主进程")
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--once", action="store_true", help="只采一次后退出")
    args = ap.parse_args(argv)

    if args.follow and args.pid is not None:
        warn("--follow 与 --pid 互斥")
        return 2
    if not args.follow and args.pid is None:
        warn("必须给 --pid 或 --follow")
        return 2

    try:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    except Exception as _e_mk:
        warn(f"创建输出目录失败: {type(_e_mk).__name__}")
        return 0

    _last_pid = args.pid
    _last_sample_ts = None
    _window = deque(maxlen=30)
    _tick = 0
    while True:
        if args.follow:
            _pid = _resolve_main_pid()
            if _pid is None:
                warn("未找到 pulse 主进程，等待下一拍")
                if args.once:
                    return 0
                time.sleep(max(1.0, float(args.interval)))
                continue
            if _last_pid is not None and _pid != _last_pid:
                _append(args.out, {"event": "pid_switch", "from": _last_pid,
                                   "to": _pid, "ts": _iso(time.time())})
            _last_pid = _pid
        else:
            _pid = args.pid

        _rec = _sample(_pid)
        if _rec is None:
            if args.follow:
                warn(f"进程不存在或不可读 pid={_pid}，等待下一拍")
                _last_pid = None
                if args.once:
                    return 0
                time.sleep(max(1.0, float(args.interval)))
                continue
            warn(f"进程不存在或不可读 pid={_pid}，退出")
            return 0

        _now = time.time()
        if _should_gap(_now, _last_sample_ts, args.interval):
            _append(args.out, {"event": "gap",
                               "seconds": round(_gap_seconds(_now, _last_sample_ts), 1),
                               "from": _iso(_last_sample_ts), "to": _iso(_now)})
        _rec = {"ts": _iso(_now), "pid": _pid, **_rec}
        if not _append(args.out, _rec):
            return 0
        _last_sample_ts = _now
        if isinstance(_rec.get("rss"), (int, float)):
            _window.append((_now, float(_rec["rss"]) / 1024.0 / 1024.0))
        _tick += 1
        if _tick % 10 == 0 and _window:
            _append(args.out, _summary(_window))
        if args.once:
            return 0
        try:
            time.sleep(max(1.0, float(args.interval)))
        except KeyboardInterrupt:
            warn("收到 KeyboardInterrupt，退出")
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as _e_top:
        warn(f"未预期异常: {type(_e_top).__name__}")
        sys.exit(0)
