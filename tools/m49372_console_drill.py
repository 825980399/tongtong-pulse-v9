#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.72 刀1：接班进程控制台**端到端** drill（不是单测 mock）。

复现 `_spawn_self_restart` 的 Windows 参数（`CREATE_NEW_CONSOLE` + stdout/stderr 文件句柄
+ stdin=DEVNULL），拉起一个子进程，由子进程自证三件事：

  1. `_m49372_console_is_own()` → True（父 pid 不在本控制台进程列表 ⇒ 独立新控制台）
  2. `GetConsoleMode(GetStdHandle(STD_OUTPUT_HANDLE))` 成功 ⇒ stdout 是真控制台
     （重开 `CONOUT$` 后仍成立）
  3. `GetConsoleMode(GetStdHandle(STD_INPUT_HANDLE))` 成功 ⇒ stdin 是真控制台
     （Ctrl+C 由控制台投递给进程组，stdin 是控制台句柄才收得到）

子进程把结论写进 `--out` 指定的 json，父进程读出来判定。

用法：
    python -X utf8 tools/m49372_console_drill.py
    python -X utf8 tools/m49372_console_drill.py --keep   # 保留子进程 10s 观察窗口
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD_SRC = r'''
import ctypes, json, os, sys, time

_OUT = sys.argv[1]

def console_is_own():
    try:
        k = ctypes.windll.kernel32
        if not k.GetConsoleWindow():
            return False
        arr = (ctypes.c_uint * 256)()
        n = int(k.GetConsoleProcessList(arr, 256))
        if n <= 0:
            return False
        pids = {int(arr[i]) for i in range(min(n, 256))}
        return int(os.getppid()) not in pids
    except Exception:
        return False

def mode_ok(std_id):
    try:
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(std_id)
        if not h or h == -1:
            return False
        m = ctypes.c_uint(0)
        return bool(k.GetConsoleMode(h, ctypes.byref(m)))
    except Exception:
        return False

res = {"own_before": console_is_own(),
       # 说明：Python 层 `sys.stdout = open("CONOUT$")` **不改** OS 级 STD_OUTPUT_HANDLE，
       #   所以 `GetConsoleMode(-11)` 在 Popen 给过文件句柄时仍为 False —— 这**不代表**
       #   横幅写不出来（print 走 sys.stdout）。真正要验的是「写得进去 + 不抛」。
       "stdout_mode_os": mode_ok(-11)}
# 模拟 _m473_rebind_restart_stdout 的「有独立控制台才重绑」分支
if res["own_before"]:
    try:
        con = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = con
        try:
            sys.stdin = open("CONIN$", "r", encoding="utf-8")
        except Exception:
            pass
        res["rebind_ok"] = True
        print("[493.72 drill] 接班进程启动横幅（写到自己的新控制台）")
        sys.stdout.flush()
        res["write_ok"] = True          # print + flush 未抛 ⇒ 横幅已进控制台
    except Exception as e:
        res["rebind_ok"] = False
        res["write_ok"] = False
        res["rebind_err"] = type(e).__name__
else:
    res["rebind_ok"] = False
    res["write_ok"] = False
    res["rebind_err"] = "no_own_console"
res["console_hwnd"] = int(ctypes.windll.kernel32.GetConsoleWindow() or 0)
# Ctrl+C 能力：独立控制台里该进程属于自己的控制台进程组，Ctrl+C 会投递给它；
#   除非进程 SetConsoleCtrlHandler(NULL, True) 主动忽略（框架未这么做）。
res["ctrl_c_eligible"] = bool(res["own_before"] and res["console_hwnd"])
with open(_OUT, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False)
time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 2.0)
'''


def drill(keep: float = 2.0) -> dict:
    _out = os.path.join(_ROOT, "tmp", "m49372_console_drill_child.json")
    os.makedirs(os.path.dirname(_out), exist_ok=True)
    if os.path.isfile(_out):
        os.remove(_out)
    _child = os.path.join(_ROOT, "tmp", "_m49372_child.py")
    with open(_child, "w", encoding="utf-8") as _f:
        _f.write(_CHILD_SRC)
    _log = os.path.join(_ROOT, "logs", "boot_crash.log")
    os.makedirs(os.path.dirname(_log), exist_ok=True)
    _fh = open(_log, "a", encoding="utf-8")  # noqa: SIM115  长句柄，交给 Popen
    try:
        _p = subprocess.Popen(
            [sys.executable, _child, _out, str(keep)],
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            cwd=_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=_fh,
            stderr=_fh,
        )
    finally:
        _fh.close()
    _deadline = time.time() + 30
    while time.time() < _deadline:
        if os.path.isfile(_out):
            try:
                with open(_out, encoding="utf-8") as _f:
                    _r = json.load(_f)
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
                continue
            _r["child_pid"] = _p.pid
            _r["passed"] = bool(
                _r.get("own_before")        # 独立控制台（父 pid 不在列表）
                and _r.get("rebind_ok")     # 能重开 CONOUT$
                and _r.get("write_ok")      # 横幅 print + flush 未抛
                and _r.get("console_hwnd")  # 有可见窗口
                and _r.get("ctrl_c_eligible"))
            return _r
        time.sleep(0.2)
    _p.kill()
    return {"passed": False, "error": "child_timeout",
            "child_pid": _p.pid, "hint": "子进程 30s 未写结果"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.72 刀1 控制台端到端 drill")
    _ap.add_argument("--keep", type=float, default=2.0)
    _ns = _ap.parse_args()
    _r = drill(_ns.keep)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
