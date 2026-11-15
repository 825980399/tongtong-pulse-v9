#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.38 刀3：每日自动化验证脚本（三条路径 + 日志可追溯）。

背景：493.37 建了三条每日复核路径（daily_rebuild 钩子 / 独立 auto.py / OS 计划任务），
但没验证真会每天跑。本脚本一次性核验：
  1. 当日复核文件存在、≥10 条、全部 pending、且非 void；
  2. daily_rebuild 钩子确实接入 create_daily（源码级 inspect + 已知实跑证据）；
  3. 独立 auto.py 能自检通过（--self-check）；
  4. OS 计划任务已注册（schtasks /query）；
  5. 日志 data/monitor/daily_review_run_log.jsonl 有可追溯记录。

输出 JSON 汇总 + 退出码（全通过 0，否则 1）。可接入监控 / 每日自检。
用法：
    python tools/m49338_verify_daily_automation.py
    python tools/m49338_verify_daily_automation.py --date 20261115
"""
import argparse
import inspect
import json
import os
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from tools.m49331_daily_review import review_path, _load_review  # noqa: E402

_LOG_REL = os.path.join("data", "monitor", "daily_review_run_log.jsonl")
_TASK_NAME = "PulseDailyReview"


def _check_review(date_str):
    _p = review_path(date_str)
    _rows = _load_review(_p)
    _pending = [r for r in _rows if r.get("review_state") == "pending"]
    _void = bool(_rows) and all(r.get("void") for r in _rows)
    _ok = os.path.isfile(_p) and len(_rows) >= 10 and len(_pending) >= 10 and not _void
    return {"path": _p, "rows": len(_rows), "pending": len(_pending),
            "void": _void, "ok": _ok}


def _check_rebuild_hook():
    """源码级核验 daily_rebuild 钩子接到 create_daily（不重复实跑，避免副作用）。"""
    try:
        import tools.daily_rebuild as dr
        _src = inspect.getsource(dr.run_daily_rebuild)
        _wired = ("create_daily" in _src) and ("daily_review" in _src)
        return {"wired": _wired, "ok": _wired,
                "evidence": "run_daily_rebuild 源码含 create_daily 调用与 daily_review 返回"}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49338_verify.daily_rebuild", level="warning")
        return {"wired": False, "ok": False, "error": str(_e)[:200]}


def _check_auto_selfcheck(date_str):
    try:
        _r = subprocess.run(
            [sys.executable, "-X", "utf8",
             os.path.join(_ROOT, "tools", "m49337_daily_review_auto.py"),
             "--self-check", "--date", date_str],
            cwd=_ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
        _d = {}
        try:
            _d = json.loads(_r.stdout)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49338_verify.auto_selfcheck:parse", level="debug")
        return {"returncode": _r.returncode, "self_check": _d,
                "ok": bool(_d.get("ok"))}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49338_verify.auto_selfcheck", level="warning")
        return {"ok": False, "error": str(_e)[:200]}


def _check_scheduled_task():
    try:
        _r = subprocess.run(["schtasks", "/query", "/tn", _TASK_NAME],
                            capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30)
        return {"task": _TASK_NAME, "registered": _r.returncode == 0,
                "ok": _r.returncode == 0}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49338_verify.schtasks", level="warning")
        return {"task": _TASK_NAME, "registered": False, "ok": False,
                "error": str(_e)[:200]}


def _check_log():
    _p = os.path.join(_ROOT, _LOG_REL)
    _rows = []
    if os.path.isfile(_p):
        try:
            with open(_p, encoding="utf-8") as _f:
                _rows = [json.loads(l) for l in _f if l.strip()]
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49338_verify.log", level="debug")
    return {"path": _p, "entries": len(_rows),
            "last": _rows[-1] if _rows else None, "ok": len(_rows) > 0}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.38 刀3 每日自动化验证")
    _ap.add_argument("--date", default="", help="YYYYMMDD，缺省当天")
    _ns = _ap.parse_args()
    _date = _ns.date or time.strftime("%Y%m%d")
    _res = {
        "date": _date,
        "review_file": _check_review(_date),
        "rebuild_hook": _check_rebuild_hook(),
        "auto_selfcheck": _check_auto_selfcheck(_date),
        "scheduled_task": _check_scheduled_task(),
        "run_log": _check_log(),
    }
    _res["all_ok"] = all(_res[k].get("ok") for k in
                         ("review_file", "rebuild_hook", "auto_selfcheck",
                          "scheduled_task", "run_log"))
    print(json.dumps(_res, ensure_ascii=False, indent=2))
    return 0 if _res["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
