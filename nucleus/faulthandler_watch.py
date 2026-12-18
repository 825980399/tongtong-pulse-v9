# -*- coding: utf-8 -*-
"""★493.350 刀2(A67)：faulthandler 独立句柄 + 主循环心跳看门狗。

Windows 说明：faulthandler 只能抓 Python 栈/部分信号，抓不到 0xC0000005 原生崩溃
（原生崩溃由 WER/CrashDumps 负责）。
"""
from __future__ import annotations

import os
import threading
import time
import sys
from nucleus._silent_except import silent_exc

_fh = None
_last_hb = time.time()
_fh_sec = 120.0
_started = False


def touch() -> None:
    global _last_hb
    _last_hb = time.time()


def enable(log_path: str = "", heartbeat_sec: float = 120.0) -> bool:
    global _fh, _fh_sec, _started
    if not log_path and ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")):
        return False
    # ★493.369 刀4(A140) + ★493.378 刀4：spawn/fork 子进程双重早退（含导入期 SpawnProcess）
    try:
        import multiprocessing as _mp
        if _mp.parent_process() is not None:
            return False
        if _mp.current_process().name != "MainProcess":
            return False
    except Exception as _e140:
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
                silent_exc(_e, "faulthandler_watch.dump", level="warning")
                touch()

def dump_all_thread_stacks(file_obj) -> None:
    """★493.377 刀1.3：抓全线程栈；3.14t freed thread state 时用 Python 层 fallback。"""
    try:
        import faulthandler
        import sys
        import tempfile
        import traceback
        _txt = ""
        _tmp = None
        try:
            _tmp = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
            faulthandler.dump_traceback(file=_tmp, all_threads=True)
            _tmp.seek(0)
            _txt = _tmp.read()
        except Exception as _e:
            silent_exc(_e, "faulthandler_watch.dump_all.stage1", level="debug")
            _txt = ""
        finally:
            if _tmp is not None:
                try:
                    _tmp.close()
                except Exception as _e:
                    silent_exc(_e, "faulthandler_watch.dump_all.close", level="debug")
        _clean = _txt.replace("<freed thread state>", "").strip()
        _valid = bool(_clean) and (('File "' in _txt) or ("Traceback" in _txt))
        if _valid:
            try:
                file_obj.write(_txt)
                file_obj.flush()
            except Exception as _e:
                silent_exc(_e, "faulthandler_watch.dump_all.write1", level="debug")
        # 始终追加 Python 层线程名/栈段（3.14t 常态无有效 faulthandler 栈；测试/排障需 MainThread 名）
        try:
            file_obj.write("=== [493.377] thread stacks (python fallback) ===\n")
            _frames = sys._current_frames()
            _cur = threading.current_thread()
            _all = list(threading.enumerate())
            if _cur not in _all:
                _all.insert(0, _cur)
            for _t in _all:
                _fr = _frames.get(_t.ident)
                try:
                    _state = "alive" if _t.is_alive() else "dead"
                except Exception as _e:
                    silent_exc(_e, "faulthandler_watch.dump_all.state", level="debug")
                    _state = "unknown"
                try:
                    file_obj.write(
                        f"\nThread name={_t.name} ident={_t.ident} daemon={_t.daemon} "
                        f"state={_state}\n")
                except Exception as _e:
                    silent_exc(_e, "faulthandler_watch.dump_all.head", level="debug")
                if _fr is not None:
                    try:
                        file_obj.write("".join(traceback.format_stack(_fr)))
                    except Exception as _e:
                        silent_exc(_e, "faulthandler_watch.dump_all.stack", level="debug")
                        try:
                            file_obj.write(f"<format_stack failed: {type(_e).__name__}>\n")
                        except Exception as _e2:
                            silent_exc(_e2, "faulthandler_watch.dump_all.failnote", level="debug")
            file_obj.flush()
        except Exception as _e:
            silent_exc(_e, "faulthandler_watch.dump_all.fallback", level="debug")
    except Exception as _e:
        silent_exc(_e, "faulthandler_watch.dump_all.outer", level="debug")
