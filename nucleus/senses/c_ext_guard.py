# -*- coding: utf-8 -*-
"""★493.358 刀2(A131)：主进程 C 扩展隔离守卫（感官桥启用时跳过本地 cv2/pyttsx3/sounddevice）。"""
from __future__ import annotations
import os

from nucleus._silent_except import silent_exc


def sensory_bridge_enabled() -> bool:
    try:
        return str(os.environ.get("PULSE_SENSORY_BRIDGE", "1")) == "1"
    except Exception as _e:
        silent_exc(_e, "c_ext_guard.sensory_bridge_enabled", level="debug")
        return True


def should_skip_local_ext(organ: str, what: str, log=None) -> bool:
    if not sensory_bridge_enabled():
        return False
    try:
        if log is not None:
            log(f"[493.358][A131] 感官桥启用，主进程跳过本地 C 扩展 organ={organ} what={what}")
    except Exception as _e:
        silent_exc(_e, "c_ext_guard.log", level="debug")
    return True
