#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.111 刀3 自测：崩溃取证四件（3a 日志尾巴 / 3b RSS 水位 / 3c 上次退出 / 3d exit_reason）。

跑法：``python tools/m493111_check_crash_forensics.py``

断言（任务书 §4.4）：
1. **3a**：临时目录 + 假 `pulse.log`（300 行）⇒ `pulse_prev_tail.log` **200 行**、
   内容 == 原文件最后 200 行、**原文件 size/mtime 不变**；`pulse.log` 缺失时回退 `pulse.log.1`；
2. **3b**：RSS 6900/7100/7600 ⇒ 无告警 / 警戒 / 高水位；7600 两次（间隔 <300s）⇒ 只 1 条；
3. **3c**：伪 `wevtutil` 输出（1074 / 6008 / 6006+6005）标签正确；空输出 ⇒ `未知`；
4. **3d**：`main.py` 的 `_crash_hook` 末尾确实调用 `write_exit_reason("uncaught_exception")`；
   实跑 `write_exit_reason` ⇒ `exit_reason.jsonl` 多一行且 `json.loads` 通过。

全程只写系统临时目录，不碰生产 `logs/`。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493111_check_crash_forensics:stdout", level="debug")

from nucleus.observability import crash_forensics as CF  # noqa: E402

MAIN_REL = "main.py"


def _check_3a(tmp: str) -> dict:
    _logs = os.path.join(tmp, "3a")
    os.makedirs(_logs, exist_ok=True)
    _src = os.path.join(_logs, "pulse.log")
    _lines = ["line-%03d\n" % _i for _i in range(1, 301)]
    with open(_src, "w", encoding="utf-8") as _f:
        _f.write("".join(_lines))
    _size0, _mtime0 = os.path.getsize(_src), os.path.getmtime(_src)
    _r = CF.preserve_prev_log_tail(_logs, 200)
    _dst = os.path.join(_logs, "pulse_prev_tail.log")
    with open(_dst, encoding="utf-8") as _f:
        _got = _f.read().splitlines(keepends=True)
    _expect = _lines[-200:]
    # 回退分支：删掉 pulse.log，只留 pulse.log.1
    os.replace(_src, _src + ".1")
    _r2 = CF.preserve_prev_log_tail(_logs, 200)
    return {
        "first_ok": _r.get("ok"), "first_lines": _r.get("lines"),
        "dst_lines": len(_got), "content_match": _got == _expect,
        "src_size_unchanged": os.path.getsize(_src + ".1") == _size0,
        "src_mtime_unchanged": os.path.getmtime(_src + ".1") == _mtime0,
        "fallback_ok": _r2.get("ok"), "fallback_src": os.path.basename(
            str(_r2.get("src") or "")),
        "fallback_lines": _r2.get("lines"),
    }


def _check_3b() -> dict:
    _t0 = 1_000_000.0
    _a = CF.rss_watermark(6900.0, 0.0, now=_t0)
    _b = CF.rss_watermark(7100.0, 0.0, now=_t0)
    _c = CF.rss_watermark(7600.0, 0.0, now=_t0)
    _d = CF.rss_watermark(7600.0, _t0, now=_t0 + 10.0)      # 10s 后：应被节流
    _e = CF.rss_watermark(7600.0, _t0, now=_t0 + 301.0)     # 301s 后：应放行
    return {
        "6900": _a, "7100": _b, "7600": _c,
        "7600_again_10s": _d, "7600_again_301s": _e,
        "levels": [_a["level"], _b["level"], _c["level"]],
        "emits": [_a["emit"], _b["emit"], _c["emit"], _d["emit"], _e["emit"]],
    }


_OUT_1074 = """Event[0]:
  Log Name: System
  Source: User32
  Date: 2026-11-25T18:00:00.000
  Event ID: 1074
Event[1]:
  Date: 2026-11-24T10:00:00.000
  Event ID: 6008
"""

_OUT_6008 = """Event[0]:
  Date: 2026-11-25T18:00:00.000
  Event ID: 6008
Event[1]:
  Date: 2026-11-25T17:00:00.000
  Event ID: 6006
"""

_OUT_6006_6005 = """Event[0]:
  Date: 2026-11-25T18:00:00.000
  Event ID: 6006
Event[1]:
  Date: 2026-11-25T17:59:00.000
  Event ID: 6005
"""


def _check_3c() -> dict:
    _now = _dt.datetime(2026, 11, 25, 20, 0, 0).timestamp()
    _r1074 = CF.last_exit_reason(_OUT_1074, now=_now)
    _r6008 = CF.last_exit_reason(_OUT_6008, now=_now)
    _r6006 = CF.last_exit_reason(_OUT_6006_6005, now=_now)
    _rempty = CF.last_exit_reason("", now=_now)
    _rold = CF.last_exit_reason(_OUT_1074, now=_now + 30 * 86400)   # 超 7 天
    return {
        "1074": _r1074[0], "6008": _r6008[0], "6006_6005": _r6006[0],
        "empty": _rempty[0], "older_than_7d": _rold[0],
        "labels_ok": ("外部重启" in _r1074[0] and "6008" in _r6008[0]
                      and "正常关机" in _r6006[0] and _rempty[0].endswith("未知")
                      and _rold[0].endswith("未知")),
    }


def _check_3d(tmp: str) -> dict:
    _logs = os.path.join(tmp, "3d")
    os.makedirs(_logs, exist_ok=True)
    _ok1 = CF.write_exit_reason("uncaught_exception", logs_dir=_logs,
                                exc_type="ValueError", exc_msg="m493111 fake")
    _ok2 = CF.write_exit_reason("normal_exit", logs_dir=_logs)
    _p = os.path.join(_logs, "exit_reason.jsonl")
    with open(_p, encoding="utf-8") as _f:
        _rows = [json.loads(_x) for _x in _f.read().splitlines() if _x.strip()]
    # 源码级：`_crash_hook` 末尾确实接了 write_exit_reason("uncaught_exception")
    _src = (_ROOT / MAIN_REL).read_text(encoding="utf-8")
    _i = _src.find("def _crash_hook(")
    _j = _src.find("sys.excepthook = _crash_hook", _i)
    _hook_body = _src[_i:_j] if (_i >= 0 and _j > _i) else ""
    return {
        "written": [_ok1, _ok2],
        "rows": len(_rows),
        "reasons": [_r.get("reason") for _r in _rows],
        "has_pid": all(isinstance(_r.get("pid"), int) for _r in _rows),
        "has_ts": all(isinstance(_r.get("ts"), (int, float)) for _r in _rows),
        "has_proc_gen_key": all("proc_gen" in _r for _r in _rows),
        "hook_hooked": ('write_exit_reason(' in _hook_body
                        and 'uncaught_exception' in _hook_body),
        "normal_exit_before_os_exit": (
            'write_exit_reason("normal_exit"' in _src),
        "no_atexit": ("atexit.register" not in _src),
    }


def main() -> int:
    _tmp = tempfile.mkdtemp(prefix="m493111_d3_")
    _out = {
        "3a": _check_3a(_tmp),
        "3b": _check_3b(),
        "3c": _check_3c(),
        "3d": _check_3d(_tmp),
    }
    _a, _b, _c, _d = _out["3a"], _out["3b"], _out["3c"], _out["3d"]
    _ok = (
        _a["first_ok"] is True and _a["first_lines"] == 200
        and _a["dst_lines"] == 200 and _a["content_match"] is True
        and _a["src_size_unchanged"] is True
        and _a["src_mtime_unchanged"] is True
        and _a["fallback_ok"] is True
        and _a["fallback_src"] == "pulse.log.1"
        and _a["fallback_lines"] == 200
        and _b["levels"] == ["", "warn", "high"]
        and _b["emits"] == [False, True, True, False, True]
        and _c["labels_ok"] is True
        and _d["written"] == [True, True]
        and _d["rows"] == 2
        and _d["reasons"] == ["uncaught_exception", "normal_exit"]
        and _d["has_pid"] and _d["has_ts"] and _d["has_proc_gen_key"]
        and _d["hook_hooked"] is True
        and _d["normal_exit_before_os_exit"] is True
        and _d["no_atexit"] is True
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
