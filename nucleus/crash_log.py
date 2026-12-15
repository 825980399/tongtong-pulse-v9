# -*- coding: utf-8 -*-
"""★493.356 刀5：崩溃日志时间戳 header + 2MB 轮转（保留 3 份）+ 测试隔离。"""
from __future__ import annotations
import os, time

from nucleus._silent_except import silent_exc

MAX_BYTES = 2 * 1024 * 1024
KEEP = 3


def crash_log_path() -> str:
    _env = os.environ.get("PULSE_CRASH_LOG")
    if _env:
        return _env
    if os.environ.get("PYTEST_CURRENT_TEST"):
        import tempfile
        return os.path.join(tempfile.gettempdir(), "pytest_pulse_crash.log")
    return os.path.join("logs", "pulse_crash.log")


def rotate_if_needed(path: str | None = None) -> str:
    p = path or crash_log_path()
    try:
        if os.path.exists(p) and os.path.getsize(p) > MAX_BYTES:
            for i in range(KEEP - 1, 0, -1):
                src, dst = (f"{p}.{i}" if i > 0 else p), f"{p}.{i + 1}"
                if os.path.exists(src):
                    os.replace(src, dst)
            os.replace(p, p + ".1")
    except OSError as _e:
        silent_exc(_e, "crash_log.rotate", level="debug")
    return p


def header_line() -> str:
    return f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] === crash segment ===\n"


def write_segment(text: str, path: str | None = None) -> str:
    p = path or crash_log_path()
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        rotate_if_needed(p)
        with open(p, "a", encoding="utf-8") as f:
            f.write(header_line())
            f.write(str(text))
            if not str(text).endswith("\n"):
                f.write("\n")
    except OSError as _e:
        silent_exc(_e, "crash_log.rotate", level="debug")
    return p


def open_for_faulthandler(path: str | None = None):
    p = path or crash_log_path()
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    rotate_if_needed(p)
    fh = open(p, "a", encoding="utf-8", errors="replace")
    fh.write(header_line()); fh.flush()
    return fh
