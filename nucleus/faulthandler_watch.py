# -*- coding: utf-8 -*-
"""★493.350 刀2(A67)：faulthandler 独立句柄 + 主循环心跳看门狗。

Windows 说明：faulthandler 只能抓 Python 栈/部分信号，抓不到 0xC0000005 原生崩溃
（原生崩溃由 WER/CrashDumps 负责）。
"""
from __future__ import annotations

import os
import threading
import time

_fh = None
_last_hb = time.time()
_fh_sec = 120.0
_started = False


def touch() -> None:
    global _last_hb
    _last_hb = time.time()


def enable(log_path: str = "", heartbeat_sec: float = 120.0) -> bool:
    global _fh, _fh_sec, _started
    # ★493.369 刀4(A140)：spawn/fork 子进程不启用 faulthandler-watch（防假 dump）
    try:
        import multiprocessing as _mp
        if _mp.parent_process() is not None:
            return False
    except Exception as _e140:
        from nucleus._silent_except import silent_exc
        silent_exc(_e140, "faulthandler_watch.enable.parent_check", level="debug")
    try:
        p = log_path or os.path.join("logs", "faulthandler.log")
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        _fh = open(p, "a", encoding="utf-8", buffering=1)  # 独立句柄、行缓冲
        import faulthandler
        faulthandler.enable(file=_fh, all_threads=True)
        _fh_sec = float(heartbeat_sec)
        touch()
        if not _started:
            _started = True
            threading.Thread(target=_loop, name="faulthandler-hb", daemon=True).start()
        _fh.write(f"[A67] faulthandler 已启用 file={p} hb={_fh_sec}s\n")
        _fh.flush()
        return True
    except Exception as _e:
        from nucleus._silent_except import silent_exc
        silent_exc(_e, "faulthandler_watch.enable", level="warning")
        return False


def _loop() -> None:
    while True:
        time.sleep(1.0)
        if time.time() - _last_hb > _fh_sec:
            try:
                import faulthandler
                if _fh:
                    _fh.write(f"[A67] 心跳>{_fh_sec:.0f}s 未动，dump Python 栈\n")
                    _fh.flush()
                    faulthandler.dump_traceback(file=_fh, all_threads=True)
                    _fh.flush()
                touch()
            except Exception as _e:
                from nucleus._silent_except import silent_exc
                silent_exc(_e, "faulthandler_watch.dump", level="warning")
                touch()
