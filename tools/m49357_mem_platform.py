#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.57 刀3：内存 2h 平台观测 + 归因（**只读** health_snapshot / top_types，不碰活体）。

背景（烛微 E6-E12）：493.56 判「非稳定泄漏」只有一句话——steady 在 12.3→6.64 波动、
91% 未归因、没有 2h 平台数据，不足以支撑「起 7 天计时」。本工具补两件事：
  1. **2h 平台采样**：每 5 分钟采 rss / growth / steady / is_leak / gc.count，
     2 小时后判 `RSS<8GB 且 steady<10 且无 >1GB 阶跃` → PASS（可起 7 天）；
  2. **归因增强**：读 `data/reports/memory/top_types_*.json`（GC 类型分布 + heap/image）
     与 `Get-Process`（WS/Private/Virtual），解释「RSS 与 GC heap 的差额去了哪」。

明确不用 `memory_by_organ` 定器官（覆盖率 0.1%、basis 非 RSS，见 493.56 报告）。

用法：
    python -X utf8 tools/m49357_mem_platform.py              # 采一次 + 出 2h 采样计划
    python -X utf8 tools/m49357_mem_platform.py --watch      # 真跑 2h（默认 120 分钟）
    python -X utf8 tools/m49357_mem_platform.py --watch --minutes 10   # 短跑自检
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_SNAP = os.path.join(_ROOT, "data", "monitor", "health_snapshot.json")
_TOP_TYPES = os.path.join(_ROOT, "data", "reports", "memory", "top_types_*.json")
_OUT_DIR = os.path.join(_ROOT, "tmp")

_RSS_LIMIT_MB = 8 * 1024
_STEADY_LIMIT = 10.0
_STEP_LIMIT_MB = 1024.0
_WINDOW_MIN = 120.0
_SAMPLE_SEC = 300.0
# ★493.58 刀4：2h 窗口内每 5 分钟 1 点 → 理论 24 点；要求 ≥12 个**有效 steady** 点
_STEADY_MIN_SAMPLES = 12


def _read_json(path: str):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49357_mem_platform.read_json", level="debug")
        return None


def _ps_mem(pid) -> dict:
    """Get-Process 读 WS/Private/Virtual（只读，失败返回空）。"""
    if not pid:
        return {}
    try:
        _cmd = (f"$p=Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; "
                "$p.WorkingSet64; $p.PrivateMemorySize64; $p.VirtualMemorySize64")
        _out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", _cmd],
            encoding="utf-8", errors="replace", timeout=20)
        _v = [int(float(x)) for x in _out.split() if x.strip()]
        if len(_v) >= 3:
            return {"ws_mb": round(_v[0] / 1048576, 1),
                    "private_mb": round(_v[1] / 1048576, 1),
                    "virtual_mb": round(_v[2] / 1048576, 1)}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49357_mem_platform.ps_mem", level="debug")
    return {}


def sample_once() -> dict:
    _s = _read_json(_SNAP) or {}
    _m = _s.get("memory") or {}
    _mp = _s.get("memory_pressure") or {}
    _gc = _s.get("gc") or {}
    _pid = _s.get("pid")
    _rec = {
        "ts": round(time.time(), 3),
        "pid": _pid,
        "rss_mb": _m.get("process_rss_mb"),
        "system_percent": _m.get("system_percent"),
        "growth_mb_per_min": _m.get("growth_mb_per_min"),
        "steady_growth_mb_per_min": _m.get("steady_growth_mb_per_min"),
        "growth_phase": _m.get("growth_phase"),
        "is_leak_signal": _m.get("is_leak_signal"),
        "rss_at_10min": _m.get("rss_at_10min"),
        "uptime_sec": _m.get("uptime_sec"),
        "gc_count": _gc.get("count"),
        "heap_mb": _mp.get("heap_mb"),
        "image_mb": _mp.get("image_mb"),
        "rss_peak_mb": _mp.get("rss_peak_mb"),
    }
    _rec.update(_ps_mem(_pid))
    return _rec


def attribution() -> dict:
    """★493.58 刀5（烛微 E20-E22）：用**真 Python heap（gc 统计）**归因。

    493.57 的错误：把 `memory.heap_mb`（定义 = `rss − image`，是「可释放靶面」）
    当成「Python heap」，于是 `rss_minus_heap` 恒等于 image，得出「差额主体是 heap
    内未 tracked」——那份数据证明不了这件事。

    本版三块拆分（口径钉死，不再硬归因）：
      * **python_heap_gc_mb** = `top_types.gc_bytes_total`（活体进程内 `gc.get_objects()`
        类型字节和，**这才是真 Python heap**）；
      * **image_mb** = `top_types.image_mb`（解释器镜像，恒定 ~168MB，不随业务增长）；
      * **native_undetermined_mb** = `RSS − python_heap_gc − image`（native/allocator/
        未 tracked/碎片，**现有数据无法再拆，明确写「归属未定」**）。
    """
    _ps = sorted(glob.glob(_TOP_TYPES))
    _latest = _read_json(_ps[-1]) if _ps else None
    _sample = sample_once()
    _rss = float(_sample.get("rss_mb") or 0)
    _gc_total = float((_latest or {}).get("gc_bytes_total") or 0) / 1048576
    _image = float((_latest or {}).get("image_mb") or 0)
    _native = (round(_rss - _gc_total - _image, 1) if _rss else None)
    _top20 = (_latest or {}).get("top20") or []
    _top = [{"type": x.get("type"), "count": x.get("count"),
             "mb": round(float(x.get("bytes") or 0) / 1048576, 1)}
            for x in _top20[:5]]
    return {
        "top_types_file": os.path.relpath(_ps[-1], _ROOT) if _ps else None,
        "top_types_count": len(_ps),
        "top_types_proc_gen": (_latest or {}).get("proc_gen"),
        "top20": _top,
        "gc_bytes_kind": (_latest or {}).get("gc_bytes_kind"),
        "gc_bytes_shallow_mb": round(float((_latest or {}).get("gc_bytes_shallow") or 0) / 1048576, 1),
        # 三块拆分（真 heap / image / native-未定）
        "python_heap_gc_mb": round(_gc_total, 1),
        "image_mb": round(_image, 1),
        "rss_mb": round(_rss, 1),
        "native_undetermined_mb": _native,
        "directions": [
            f"真 Python heap（gc tracked）≈{_gc_total:.0f}MB：dict/tuple/list/PulseNode 等类型字节和",
            f"解释器镜像 {_image:.0f}MB：恒定，不随业务增长",
            (f"native/未 tracked/碎片 ≈{_native}MB：**归属未定**（现有数据无法再拆，"
             f"需 tracemalloc 常驻或 /proc 级采样）" if _native is not None
             else "native/未 tracked/碎片：数据不足，归属未定"),
        ],
        "note": ("`memory.heap_mb` 的语义是 **rss − image（可释放靶面）**，不是 Python heap；"
                 "493.57 拿它当 heap 归因是错的，本版已改用 gc_bytes_total；"
                 "不用 memory_by_organ 定器官（覆盖率 0.1%、basis 非 RSS）"),
    }


def judge(samples: list[dict]) -> dict:
    """2h 平台判定（★493.58 刀4：修「steady=None 假 PASS」）。

    493.57 的漏洞：`steady=None` 时 `_max_steady=0.0`，会被当成「steady=0 达标」
    → 1 个 ramp 期采样点也判 PASS。现在必须：
      * 窗口 ≥108 分钟，**且**
      * **有效 steady 采样点 ≥12**（21:15 重启后长时间 ramp，不能让 0/1 个点冒充 steady），**且**
      * max RSS<8GB、max steady<10、max step<1GB。
    任一条不满足：`status=sampling|invalid_steady`，`passed=False`（不假 PASS）。
    """
    _rss = [float(x["rss_mb"]) for x in samples if isinstance(x.get("rss_mb"), (int, float))]
    _steady = [float(x["steady_growth_mb_per_min"]) for x in samples
               if isinstance(x.get("steady_growth_mb_per_min"), (int, float))]
    _steps = [abs(_rss[i] - _rss[i - 1]) for i in range(1, len(_rss))]
    _span = ((samples[-1]["ts"] - samples[0]["ts"]) / 60.0) if len(samples) >= 2 else 0.0
    _max_rss = max(_rss) if _rss else 0.0
    _max_steady = max(_steady) if _steady else 0.0
    _max_step = max(_steps) if _steps else 0.0
    _enough = _span >= (_WINDOW_MIN * 0.9)
    _steady_ok = len(_steady) >= _STEADY_MIN_SAMPLES
    _metric_ok = (_max_rss < _RSS_LIMIT_MB and _max_steady < _STEADY_LIMIT
                  and _max_step < _STEP_LIMIT_MB)
    _ok = bool(_enough and _steady_ok and _metric_ok)
    if not _enough:
        _status = "sampling"
        _detail = (f"已采 {len(samples)} 点 / {_span:.0f} 分钟（需 ≥{_WINDOW_MIN * 0.9:.0f}）；"
                   f"有效 steady 点 {len(_steady)}（需 ≥{_STEADY_MIN_SAMPLES}）；"
                   f"当前 max RSS={_max_rss:.0f}MB、max steady={_max_steady:.1f}MB/min")
    elif not _steady_ok:
        _status = "invalid_steady"
        _detail = (f"窗口 {_span:.0f} 分钟够，但有效 steady 点只有 {len(_steady)}"
                   f"（需 ≥{_STEADY_MIN_SAMPLES}）——ramp/重启期不能当 steady 判达标")
    else:
        _status = "pass" if _ok else "fail"
        _detail = (f"窗口 {_span:.0f} 分钟、steady 点 {len(_steady)}："
                   f"max RSS={_max_rss:.0f}MB（<{_RSS_LIMIT_MB}）、"
                   f"max steady={_max_steady:.1f}（<{_STEADY_LIMIT}）、"
                   f"max step={_max_step:.0f}MB（<{_STEP_LIMIT_MB:.0f}）")
    return {"status": _status, "passed": bool(_ok),
            "span_min": round(_span, 1), "samples": len(samples),
            "steady_samples": len(_steady),
            "max_rss_mb": round(_max_rss, 1), "max_steady": round(_max_steady, 2),
            "max_step_mb": round(_max_step, 1),
            "limits": {"rss_mb": _RSS_LIMIT_MB, "steady": _STEADY_LIMIT,
                       "step_mb": _STEP_LIMIT_MB, "window_min": _WINDOW_MIN,
                       "steady_min_samples": _STEADY_MIN_SAMPLES},
            "detail": _detail}


def watch(minutes: float = _WINDOW_MIN, interval: float = _SAMPLE_SEC) -> dict:
    _end = time.time() + minutes * 60
    _samples: list[dict] = []
    while True:
        _samples.append(sample_once())
        if time.time() + interval > _end:
            break
        time.sleep(interval)
    _samples.append(sample_once())
    return {"samples": _samples, "judgement": judge(_samples),
            "attribution": attribution()}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.57 内存 2h 平台观测（只读）")
    _ap.add_argument("--watch", action="store_true", help="真跑采样（默认 120 分钟）")
    _ap.add_argument("--minutes", type=float, default=_WINDOW_MIN)
    _ap.add_argument("--interval", type=float, default=_SAMPLE_SEC, help="采样间隔秒（默认 300）")
    _ap.add_argument("--out-dir", default="")
    _ns = _ap.parse_args()
    try:
        if _ns.watch:
            _r = watch(_ns.minutes, max(1.0, _ns.interval))
        else:
            _one = sample_once()
            _r = {"samples": [_one], "judgement": judge([_one]),
                  "attribution": attribution(),
                  "plan": (f"每 {_SAMPLE_SEC / 60:.0f} 分钟采一次、连续 {_WINDOW_MIN:.0f} 分钟；"
                           f"判定：RSS<{_RSS_LIMIT_MB}MB 且 steady<{_STEADY_LIMIT} 且 "
                           f"无 >{_STEP_LIMIT_MB:.0f}MB 阶跃"),
                  "note": "本次只采一次（未 --watch）；活体长跑中，脚本只读不干扰"}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49357_mem_platform.main", level="warning")
        print(f"[m49357] 采样失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49357_mem_platform.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49357] 报告 {_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
