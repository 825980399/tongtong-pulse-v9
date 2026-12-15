# -*- coding: utf-8 -*-
"""★493.356 刀3.3：启动标记（检测上次是否硬杀）。"""
from __future__ import annotations
import json, os, time

from nucleus._silent_except import silent_exc


def marker_path() -> str:
    return os.environ.get("PULSE_RUNTIME_STARTED_PATH") or os.path.join("data", "runtime_started.json")


def mark_started() -> dict | None:
    """写启动标记；若上次标记仍在，返回上次内容（供上层告警）。"""
    p = marker_path()
    prev = None
    try:
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    prev = json.load(f)
            except (OSError, ValueError) as _e:
                silent_exc(_e, "runtime_marker.parse", level="debug")
                prev = {}
    except OSError as _e:
        silent_exc(_e, "runtime_marker.stat", level="debug")
        prev = None
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "started_at": time.time(),
                       "started_at_str": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
        os.replace(tmp, p)
    except OSError as _e:
        silent_exc(_e, "runtime_marker.write", level="debug")
    return prev


def clear_started() -> None:
    try:
        os.remove(marker_path())
    except OSError as _e:
        silent_exc(_e, "runtime_marker.clear", level="debug")
