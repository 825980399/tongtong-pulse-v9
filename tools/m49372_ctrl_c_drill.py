#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.72 刀1 附：Ctrl+C 端到端验证（真的发 CTRL_C_EVENT，不是推断）。

流程：
  1. 用 `CREATE_NEW_CONSOLE` 拉起一个只 sleep 的测试子进程（模拟接班进程）；
  2. 父进程 `FreeConsole` + `AttachConsole(child_pid)` 附到**子进程的控制台**；
  3. `SetConsoleCtrlHandler(None, True)` 保护自己不被连坐；
  4. `GenerateConsoleCtrlEvent(CTRL_C_EVENT, 0)` 发给该控制台所有进程；
  5. 1.5s 后看子进程是否已退出（`poll() is not None`）。

退出码：0 = Ctrl+C 成功终止子进程；1 = 未终止（说明收不到 Ctrl+C）。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402


def drill() -> dict:
    _log = os.path.join(_ROOT, "logs", "boot_crash.log")
    os.makedirs(os.path.dirname(_log), exist_ok=True)
    _fh = open(_log, "a", encoding="utf-8")  # noqa: SIM115
    try:
        _p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"],
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            cwd=_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=_fh,
            stderr=_fh,
        )
    finally:
        _fh.close()
    _res = {"child_pid": _p.pid}
    time.sleep(2.0)
    if _p.poll() is not None:
        return {"passed": False, "error": "child_exited_early", **_res}
    _k = ctypes.windll.kernel32  # type: ignore[attr-defined]
    _res["free_console"] = bool(_k.FreeConsole())
    _res["attach_console"] = bool(_k.AttachConsole(_p.pid))
    if not _res["attach_console"]:
        _res["attach_err"] = int(_k.GetLastError())
        try:
            _p.kill()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49372_ctrl_c_drill.kill_after_attach_fail",
                       level="debug")
        return {"passed": False, **_res}
    # 保护自己不被连坐
    _k.SetConsoleCtrlHandler(None, True)
    _res["send_event"] = bool(_k.GenerateConsoleCtrlEvent(0, 0))   # CTRL_C_EVENT → 该控制台全体
    if not _res["send_event"]:
        _res["send_err"] = int(_k.GetLastError())
    time.sleep(1.5)
    _res["child_exited"] = _p.poll() is not None
    _res["child_exit_code"] = _p.poll()
    if not _res["child_exited"]:
        try:
            _p.kill()
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49372_ctrl_c_drill.kill_not_exited", level="debug")
    _res["passed"] = bool(_res.get("send_event") and _res.get("child_exited"))
    return _res


def main() -> int:
    try:
        _r = drill()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49372_ctrl_c_drill.main", level="warning")
        _r = {"passed": False, "error": f"{type(_e).__name__}: {_e}"}
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
